"""Chat routes: single-shot JSON and SSE streaming."""

import hmac
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sse_starlette import JSONServerSentEvent
from sse_starlette.sse import EventSourceResponse

from app.api.dependencies import get_container
from app.core.exceptions import InvalidRequestError, UnauthorizedError
from app.repositories.models import DiagnosisRun, ObservationRow, SessionRow
from app.schemas.chat import ChatRequest, ChatResponse
from app.services.container import AppContainer

router = APIRouter(tags=["chat"])


OWNER = "dbpilot-local"


def authorize_live(request: Request, container: AppContainer) -> None:
    settings = container.settings
    secret = settings.dbpilot_live_token.get_secret_value()
    provided = request.headers.get("authorization", "")
    if (
        settings.domain != "dbpilot"
        or not settings.dbpilot_live
        or len(secret) < 24
        or not hmac.compare_digest(provided.encode(), f"Bearer {secret}".encode())
    ):
        raise UnauthorizedError("Live diagnostics require a configured lab token")


def authorize_payload(payload: ChatRequest, request: Request, container: AppContainer) -> None:
    if payload.target_id:
        authorize_live(request, container)
        if payload.replay_id:
            raise InvalidRequestError("Live and replay inputs are mutually exclusive")
        payload.user_id = OWNER
    elif payload.user_id == OWNER:
        raise UnauthorizedError()


@router.get("/diagnoses/{run_id}")
async def get_report(
    run_id: str, request: Request, container: AppContainer = Depends(get_container)
) -> dict:
    authorize_live(request, container)
    async with container.session_factory() as db:
        row = await db.get(DiagnosisRun, run_id)
        if not row or row.owner_id != OWNER:
            raise HTTPException(status_code=404, detail="Report not found")
        observations = await db.scalars(
            select(ObservationRow)
            .where(ObservationRow.run_id == run_id)
            .order_by(ObservationRow.tool.desc())
        )
        return {
            "status": row.status,
            "diagnosis": {
                **json.loads(row.report),
                "observations": [json.loads(o.payload) for o in observations],
            },
            "citations": json.loads(row.citations),
        }


@router.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    request: Request,
    container: AppContainer = Depends(get_container),
) -> ChatResponse:
    """Answer one turn and return the full JSON response."""
    authorize_payload(payload, request, container)
    return await container.chat_service.chat(payload, trace_id=request.state.trace_id)


@router.post("/chat/stream")
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    container: AppContainer = Depends(get_container),
) -> EventSourceResponse:
    """Answer one turn as an SSE stream of node, token and answer events."""

    authorize_payload(payload, request, container)

    # Return HTTP 401 before the SSE response headers are sent. The service checks again.
    if payload.session_id:
        async with container.session_factory() as db:
            row = await db.get(SessionRow, payload.session_id)
            if row is not None and row.user_id != payload.user_id:
                raise UnauthorizedError("Session owner mismatch")

    async def events():
        async for item in container.chat_service.stream(payload, trace_id=request.state.trace_id):
            yield JSONServerSentEvent(item)

    return EventSourceResponse(events())
