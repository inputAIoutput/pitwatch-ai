from fastapi import APIRouter, Query, Request, WebSocket
from pitwatch.api.broadcaster import PositionBroadcaster
from pitwatch.api.schemas import StreamDelayStatusResponse, StreamDelayUpdateRequest

router = APIRouter(prefix="/v1/stream", tags=["stream"])


@router.websocket("/positions")
async def websocket_positions_stream(
    websocket: WebSocket,
    interval: float = Query(default=0.2, ge=0.01, le=1.0, description="Broadcast interval in seconds (0.2s = 5Hz)"),
):
    state = websocket.app.state.session_state
    delay_buffer = getattr(websocket.app.state, "delay_buffer", None)
    broadcaster = PositionBroadcaster(session_state=state, delay_buffer=delay_buffer)
    await broadcaster.stream_to_client(websocket, interval=interval)


@router.get("/delay", response_model=StreamDelayStatusResponse)
async def get_stream_delay(request: Request):
    delay_buffer = getattr(request.app.state, "delay_buffer", None)
    if delay_buffer is None:
        return StreamDelayStatusResponse(
            enabled=False,
            delay_seconds=0.0,
            max_delay_seconds=60.0,
            buffered_seconds=0.0,
            is_buffering=False,
        )
    return StreamDelayStatusResponse(**delay_buffer.get_status())


@router.post("/delay", response_model=StreamDelayStatusResponse)
async def set_stream_delay(request: Request, payload: StreamDelayUpdateRequest):
    delay_buffer = getattr(request.app.state, "delay_buffer", None)
    if delay_buffer is None:
        return StreamDelayStatusResponse(
            enabled=False,
            delay_seconds=0.0,
            max_delay_seconds=60.0,
            buffered_seconds=0.0,
            is_buffering=False,
        )
    return StreamDelayStatusResponse(**delay_buffer.set_delay(payload.delay_seconds))
