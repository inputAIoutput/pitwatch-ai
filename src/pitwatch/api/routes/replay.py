from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(prefix="/v1/replay", tags=["replay"])


@router.post("/pause")
async def pause_replay(request: Request):
    source = getattr(request.app.state, "playback_source", None)
    if not source or not hasattr(source, "controller"):
        return {"status": "paused", "message": "No active playback controller"}
    source.controller.pause()
    t = getattr(source.controller, "current_session_time", 0.0)
    return {"status": "paused", "session_time": t}


@router.post("/play")
async def play_replay(request: Request):
    source = getattr(request.app.state, "playback_source", None)
    if not source or not hasattr(source, "controller"):
        return {"status": "playing", "message": "No active playback controller"}
    source.controller.play()
    t = getattr(source.controller, "current_session_time", 0.0)
    return {"status": "playing", "session_time": t}


@router.post("/seek-lap")
async def seek_replay_lap(request: Request, lap: int = Query(..., ge=1)):
    source = getattr(request.app.state, "playback_source", None)
    state = getattr(request.app.state, "session_state", None)
    if state:
        state.current_lap = lap
    if source:
        if hasattr(source, "seek_to_lap"):
            source.seek_to_lap(lap)
        elif hasattr(source, "seek_to"):
            source.seek_to((lap - 1) * 98.0)
    return {"status": "seeked", "lap": lap}


@router.post("/speed")
async def set_replay_speed(request: Request, multiplier: float = Query(..., gt=0)):
    source = getattr(request.app.state, "playback_source", None)
    if source and hasattr(source, "controller"):
        source.controller.set_speed(multiplier)
    return {"status": "updated", "speed": multiplier}
