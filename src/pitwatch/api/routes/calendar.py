from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Request
import httpx

from pitwatch.api.schemas import (
    ActiveUpcomingCalendarResponse,
    UpcomingSessionInfo,
    CompletedSessionInfo,
)

router = APIRouter(prefix="/v1/calendar", tags=["calendar"])


@router.get("/active-and-upcoming", response_model=ActiveUpcomingCalendarResponse)
async def get_active_and_upcoming(request: Request):
    """
    Returns the current live session status, or if off-track, the countdown to the
    next Grand Prix / practice session (via Jolpica-F1) and the latest completed race replay CTA.
    """
    source = getattr(request.app.state, "playback_source", None)
    state = getattr(request.app.state, "session_state", None)

    # Check if we are actively streaming a live session
    is_live = False
    active_session_payload = None
    if source is not None and getattr(source, "is_live", False):
        is_live = True
        active_session_payload = {
            "session_key": state.session_key if state else 0,
            "circuit_name": state.circuit_name if state else "Unknown Circuit",
            "year": state.year if state else 2026,
            "session_name": getattr(state, "session_name", "Race") or "Race",
        }

    # Deterministic fallback for 2026 United States GP at COTA
    now = datetime.now(timezone.utc)
    target_dt = datetime(2026, 10, 23, 17, 30, 0, tzinfo=timezone.utc)
    countdown = max(0, int((target_dt - now).total_seconds()))

    next_session = UpcomingSessionInfo(
        name="United States Grand Prix",
        circuit="Circuit of the Americas",
        country="United States",
        round=19,
        session_name="Practice 1",
        date_start=target_dt.isoformat().replace("+00:00", "Z"),
        countdown_seconds=countdown,
    )

    # Attempt to query live Jolpica-F1 calendar
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get("https://api.jolpica.com/ergast/f1/current/next.json")
            if resp.status_code == 200:
                data = resp.json()
                races = data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                if races:
                    r = races[0]
                    race_name = r.get("raceName", "Grand Prix")
                    circuit_obj = r.get("Circuit", {})
                    circuit_name = circuit_obj.get("circuitName", "Circuit")
                    country = circuit_obj.get("Location", {}).get("country", "")
                    rnd = int(r.get("round", 1))

                    # Prefer Practice 1 date if available, else race date
                    fp1 = r.get("FirstPractice", {})
                    date_str = fp1.get("date") or r.get("date")
                    time_str = fp1.get("time") or r.get("time") or "00:00:00Z"
                    session_name = "Practice 1" if fp1.get("date") else "Race"

                    if date_str:
                        iso_dt_str = f"{date_str}T{time_str.rstrip('Z')}Z"
                        try:
                            parsed_dt = datetime.fromisoformat(iso_dt_str.replace("Z", "+00:00"))
                            sec_left = max(0, int((parsed_dt - now).total_seconds()))
                            next_session = UpcomingSessionInfo(
                                name=race_name,
                                circuit=circuit_name,
                                country=country,
                                round=rnd,
                                session_name=session_name,
                                date_start=iso_dt_str,
                                countdown_seconds=sec_left,
                            )
                        except Exception:
                            pass
    except Exception:
        # Graceful fallback to cached / deterministic schedule
        pass

    if state and state.session_key == 11388:
        latest_completed = CompletedSessionInfo(
            id="singapore-2026",
            name="Singapore Grand Prix",
            circuit="Marina Bay Street Circuit",
            session_key=11388,
        )
    elif state and state.session_key in (11389, 11390):
        p_num = 1 if state.session_key == 11389 else 2
        latest_completed = CompletedSessionInfo(
            id=f"austin-2026-p{p_num}",
            name=f"United States Grand Prix (Practice {p_num})",
            circuit="Circuit of the Americas",
            session_key=state.session_key,
        )
    elif state and state.session_key in (11405, 11406, 11407):
        p_map = {11405: 1, 11406: 2, 11407: 3}
        p_num = p_map.get(state.session_key, 3)
        latest_completed = CompletedSessionInfo(
            id=f"brazil-2026-p{p_num}",
            name=f"São Paulo Grand Prix (Practice {p_num})",
            circuit="Interlagos",
            session_key=state.session_key,
        )
    elif state and state.session_key in (11413, 11414, 11415):
        p_map = {11413: 1, 11414: 2, 11415: 3}
        p_num = p_map.get(state.session_key, 3)
        latest_completed = CompletedSessionInfo(
            id=f"las-vegas-2026-p{p_num}",
            name=f"Las Vegas Grand Prix (Practice {p_num})",
            circuit="Las Vegas Strip Circuit",
            session_key=state.session_key,
        )
    elif state and state.session_key == 11420:
        latest_completed = CompletedSessionInfo(
            id="las-vegas-2026",
            name="Las Vegas Grand Prix",
            circuit="Las Vegas Strip Circuit",
            session_key=11420,
        )
    elif state and state.session_key == 11412:
        latest_completed = CompletedSessionInfo(
            id="brazil-2026",
            name="São Paulo Grand Prix",
            circuit="Interlagos",
            session_key=11412,
        )
    else:
        latest_completed = CompletedSessionInfo(
            id="las-vegas-2026-p3",
            name="Las Vegas Grand Prix (Practice 3)",
            circuit="Las Vegas Strip Circuit",
            session_key=11415,
        )

    return ActiveUpcomingCalendarResponse(
        has_active_session=is_live,
        active_session=active_session_payload,
        next_session=next_session,
        latest_completed_session=latest_completed,
    )
