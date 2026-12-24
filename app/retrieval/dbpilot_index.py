"""DBPilot's small, versioned local corpus. Only declared public material is indexed."""

import hashlib
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from app.providers.base import EmbeddingProvider
from app.schemas.retrieval import RetrievedChunk


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^(mysql|redis)_[a-z0-9_]+$")
    path: str
    component: Literal["mysql", "redis"]
    version: str
    kind: Literal["card", "sop", "incident"]
    reference: str = Field(pattern=r"^https://")
    origin: Literal["original", "synthetic"]
    scope: Literal["public"]
    usage: Literal["retrieval"]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:20]


def sections(doc: Document, body: str) -> list[tuple[str, str]]:
    if doc.kind == "sop":
        # Stable anchors independent of step order.
        headings = {"确认范围": "scope", "核对证据": "checks", "停止条件": "stop"}
        steps = {}
        for part in re.split(r"(?m)^## ", body):
            if not part.strip():
                continue
            heading, _, text = part.partition("\n")
            if heading not in headings or heading in steps or not text.strip():
                raise ValueError(f"Invalid SOP step in {doc.id}")
            steps[heading] = text.strip()
        if steps.keys() != headings.keys():
            raise ValueError(f"Incomplete SOP {doc.id}")
        return [(anchor, heading + "：" + steps[heading]) for heading, anchor in headings.items()]
    if doc.kind == "incident":
        if re.findall(r"(?m)^## (.+)$", body) != ["现象", "观测", "判断"]:
            raise ValueError(f"Incomplete incident {doc.id}")
        return [("case", "模拟案例 · " + body.replace("## ", ""))]
    return [("main", body)]


def read_corpus(root: Path) -> list[RetrievedChunk]:
    chunks = []
    seen = set()
    for line in (root / "manifest.jsonl").read_text(encoding="utf8").splitlines():
        if not line.strip():
            continue
        doc = Document.model_validate_json(line)
        path = (root / doc.path).resolve()
        if (
            doc.id in seen
            or not doc.id.startswith(doc.component + "_")
            or doc.path != f"{doc.kind}/{doc.id}.md"
            or not path.is_relative_to(root.resolve())
        ):
            raise ValueError(f"Invalid or duplicate manifest entry {doc.id}")
        seen.add(doc.id)
        raw = path.read_text(encoding="utf8").strip()
        heading, _, body = raw.partition("\n")
        if not heading.startswith("# ") or not body.strip():
            raise ValueError(f"Missing title or body for {doc.id}")
        title = heading[2:].strip()
        revision = digest(raw)
        for anchor, text in sections(doc, body.strip()):
            evidence = f"{doc.id}#{anchor}"
            for i, offset in enumerate(range(0, len(text), 420)):
                content = title + "\n" + text[offset : offset + 420]
                chunks.append(
                    RetrievedChunk(
                        chunk_id=f"{evidence}@{revision}.{i}",
                        document_id=doc.id,
                        title=title,
                        section=anchor,
                        content=content,
                        chunk_index=i,
                        score=0,
                        policy_version=revision,
                        metadata={
                            **doc.model_dump(),
                            "evidence_id": evidence,
                            "revision": revision,
                        },
                    )
                )
    if not chunks:
        raise ValueError("Empty corpus")
    return chunks


class Snapshot(BaseModel):
    model: str
    dim: int = Field(gt=0)
    chunks: list[RetrievedChunk] = Field(min_length=1)
    vectors: list[list[FiniteFloat]]

    def validate_vectors(self) -> None:
        if len(self.chunks) != len(self.vectors) or any(len(v) != self.dim for v in self.vectors):
            raise ValueError("Incomplete or incompatible embedding set")

    @property
    def version(self) -> str:
        return digest(self.model_dump_json())


def atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf8", delete=False, dir=path.parent) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)


class Index:
    def __init__(self, folder: Path, model: str, embedder: EmbeddingProvider):
        self.folder = folder / digest(model)
        self.pointer = self.folder / "active"
        self.model = model
        self.embedder = embedder

    def read(self, version: str | None = None) -> Snapshot:
        version = version or self.pointer.read_text(encoding="utf8").strip()
        if not re.fullmatch("[a-f0-9]{20}", version):
            raise ValueError("Invalid index version")
        snap = Snapshot.model_validate_json((self.folder / f"{version}.json").read_bytes())
        snap.validate_vectors()
        if snap.version != version or snap.model != self.model or snap.dim != self.embedder.dim:
            raise ValueError("Index checksum or embedding configuration mismatch")
        return snap

    def activate(self, version: str) -> None:
        self.read(version)
        atomic_write(self.pointer, version)

    async def build(self, root: Path) -> tuple[Snapshot, int]:
        chunks = read_corpus(root)
        vectors = {}
        if self.pointer.exists():
            prev = self.read()
            vectors = {c.content: v for c, v in zip(prev.chunks, prev.vectors, strict=True)}
        pending = list(dict.fromkeys(c.content for c in chunks if c.content not in vectors))
        for start in range(0, len(pending), 16):
            batch = pending[start : start + 16]
            new = await self.embedder.embed(batch)
            vectors.update(zip(batch, new, strict=True))
        snap = Snapshot(
            model=self.model,
            dim=self.embedder.dim,
            chunks=chunks,
            vectors=[vectors[c.content] for c in chunks],
        )
        snap.validate_vectors()
        version = snap.version
        atomic_write(self.folder / f"{version}.json", snap.model_dump_json())
        self.activate(version)
        return snap, len(pending)
