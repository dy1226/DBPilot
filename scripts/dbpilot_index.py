"""Build, inspect or roll back an offline DBPilot index before starting the API."""

import argparse
import asyncio
from pathlib import Path

from app.config.settings import Settings
from app.retrieval.dbpilot import make_index


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["build", "list", "activate"])
    parser.add_argument("--version")
    args = parser.parse_args()
    settings = Settings()
    index = make_index(settings)
    if args.operation == "list":
        active = index.pointer.read_text() if index.pointer.exists() else ""
        for item in sorted(index.folder.glob("*.json")):
            print("*" if item.stem == active else "-", item.stem)
        return
    if args.operation == "activate":
        if not args.version:
            parser.error("activate requires --version")
        index.activate(args.version)
        print("active", args.version)
        return
    snapshot, count = await index.build(Path(settings.dbpilot_corpus_dir))
    print(
        "version",
        snapshot.version,
        "model",
        snapshot.model,
        "chunks",
        len(snapshot.chunks),
        "embedded",
        count,
        "reused",
        len(snapshot.chunks) - count,
    )


if __name__ == "__main__":
    asyncio.run(main())
