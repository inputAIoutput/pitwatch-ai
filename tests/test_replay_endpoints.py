import pytest
from fastapi.testclient import TestClient
from pitwatch.api.app import create_app
from pitwatch.state.session import LiveSessionState
from pitwatch.ingestion.source import PlaybackController

class DummySource:
    def __init__(self):
        self.controller = PlaybackController()
        self.current_lap = 1
        self.frames = []
    def seek_to(self, t):
        self.controller.seek(t)
    def seek_to_lap(self, lap):
        self.current_lap = lap

def test_replay_pause_play_seek_endpoints():
    state = LiveSessionState(session_key=11388, circuit_name="Marina Bay", year=2026)
    source = DummySource()
    app = create_app(session_state=state, playback_source=source)
    client = TestClient(app)
    
    # 1. Pause
    r = client.post("/v1/replay/pause")
    assert r.status_code == 200
    assert r.json()["status"] == "paused"
    
    # 2. Play
    r = client.post("/v1/replay/play")
    assert r.status_code == 200
    assert r.json()["status"] == "playing"
    
    # 3. Seek Lap
    r = client.post("/v1/replay/seek-lap", params={"lap": 5})
    assert r.status_code == 200
    assert r.json()["lap"] == 5
