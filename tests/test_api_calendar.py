import pytest
from fastapi.testclient import TestClient
from pitwatch.api.app import create_app
from pitwatch.state.session import LiveSessionState


def test_calendar_active_and_upcoming_offline():
    state = LiveSessionState(session_key=11388, circuit_name="Marina Bay Street Circuit")
    app = create_app(session_state=state)
    client = TestClient(app)

    response = client.get("/v1/calendar/active-and-upcoming")
    assert response.status_code == 200
    data = response.json()

    assert "has_active_session" in data
    assert "next_session" in data
    assert data["next_session"] is not None
    assert "name" in data["next_session"]
    assert "countdown_seconds" in data["next_session"]
    assert data["next_session"]["countdown_seconds"] >= 0

    assert "latest_completed_session" in data
    assert data["latest_completed_session"]["session_key"] == 11388
    assert "Singapore" in data["latest_completed_session"]["name"]
