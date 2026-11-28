from typing import Optional
from fastapi import APIRouter, Query, Request
from pitwatch.api.schemas import RaceControlMessagesResponse, SessionCurrentResponse

router = APIRouter(prefix="/v1/session", tags=["session"])


@router.get("/current", response_model=SessionCurrentResponse)
async def get_current_session(request: Request):
    delay_buffer = getattr(request.app.state, "delay_buffer", None)
    if delay_buffer is not None:
        delayed = delay_buffer.get_session_summary()
        if delayed is not None:
            return SessionCurrentResponse(**delayed)
    state = request.app.state.session_state
    summary = state.get_session_summary()
    return SessionCurrentResponse(**summary)


@router.get("/race-control", response_model=RaceControlMessagesResponse)
async def get_race_control_messages(
    request: Request,
    category: Optional[str] = Query(default=None, description="Filter by category (Flag, Drs, SafetyCar, Other)"),
    flag: Optional[str] = Query(default=None, description="Filter by flag (YELLOW, GREEN, RED, BLUE, CHEQUERED)"),
    limit: Optional[int] = Query(default=None, ge=1, description="Limit number of recent messages returned"),
):
    """Retrieve official FIA Race Director and Race Control notices for the active session."""
    state = request.app.state.session_state
    delay_buffer = getattr(request.app.state, "delay_buffer", None)
    delayed_rc = delay_buffer.get_race_control() if delay_buffer is not None else None
    if delayed_rc is not None:
        session_time, msgs = delayed_rc
        if category:
            cat_upper = category.upper()
            msgs = [
                m for m in msgs
                if str(m.get("Category") or m.get("category", "")).upper() == cat_upper
            ]
        if flag:
            flag_upper = flag.upper()
            msgs = [
                m for m in msgs
                if str(m.get("Flag") or m.get("flag", "")).upper() == flag_upper
            ]
        if limit and limit > 0:
            msgs = msgs[-limit:]
        return RaceControlMessagesResponse(
            session_key=state.session_key,
            current_session_time=session_time,
            total_messages=len(msgs),
            messages=msgs,
        )

    msgs = state.get_race_control_messages(category=category, flag=flag, limit=limit)
    return RaceControlMessagesResponse(
        session_key=state.session_key,
        current_session_time=state.current_session_time,
        total_messages=len(msgs),
        messages=msgs,
    )
