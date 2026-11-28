from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient

from pitwatch.api.app import create_app
from pitwatch.api.delay_buffer import LiveDelayBuffer
from pitwatch.models.frame import CarPositionTick, ReplayFrame, TelemetryTick, WeatherTick
from pitwatch.state.session import LiveSessionState


def _make_state() -> LiveSessionState:
    state = LiveSessionState(
        session_key=11422,
        circuit_name="Lusail",
        year=2026,
        session_name="Practice 2",
    )
    state.register_driver(12, "ANT", "Mercedes", "00D7B6")
    state.register_driver(3, "VER", "Red Bull Racing", "4781D7")
    return state


def test_delay_buffer_zero_delay_and_disabled_bypass():
    state = _make_state()
    buf = LiveDelayBuffer(state, max_delay_seconds=60.0, delay_seconds=0.0, enabled=True)

    # Capture a snapshot at t=100.0
    state.ingest_frame(
        ReplayFrame(
            session_time=10.0,
            timestamp=datetime.now(timezone.utc),
            positions=[CarPositionTick(driver_number=12, x=-1051.0, y=-1077.0, progress=0.10)],
            telemetry=[TelemetryTick(driver_number=12, speed=250, rpm=11000, throttle=100, brake=0, gear=7, drs=1)],
            weather=WeatherTick(track_temperature=28.0, air_temperature=24.0, humidity=70.0),
        )
    )
    buf.capture_tick(now_ts=100.0, force_all=True)

    # At delay == 0.0, all getters must return None (direct zero-overhead live bypass)
    assert buf.get_positions(now_ts=100.5) is None
    assert buf.get_telemetry(now_ts=100.5) is None
    assert buf.get_weather(now_ts=100.5) is None
    assert buf.get_session_summary(now_ts=100.5) is None
    assert buf.get_race_control(now_ts=100.5) is None

    # Disabled buffer must never record or return delayed frames even if set_delay is called
    disabled_buf = LiveDelayBuffer(state, max_delay_seconds=60.0, delay_seconds=30.0, enabled=False)
    disabled_buf.capture_tick(now_ts=100.0, force_all=True)
    status = disabled_buf.set_delay(20.0, now_ts=101.0)
    assert status["enabled"] is False
    assert status["delay_seconds"] == 0.0
    assert disabled_buf.get_positions(now_ts=101.0) is None


def test_delay_buffer_synchronizes_all_streams_without_spoilers():
    state = _make_state()
    buf = LiveDelayBuffer(state, max_delay_seconds=60.0, delay_seconds=0.0, enabled=True)

    # Simulate 20 seconds of live session (t = 1000.0 .. 1019.0)
    # At t=1010.0: Yellow flag deployed & track temp drops from 28.0 -> 26.5
    for sec in range(20):
        t = 1000.0 + sec
        prog = round(0.05 + sec * 0.02, 4)
        spd = 200 + sec * 5
        temp = 28.0 if sec < 10 else 26.5
        state.session_remaining_seconds = 3600 - sec
        state._clock_updated_at = None  # deterministic remaining seconds for test
        if sec == 10:
            state.add_race_control_message({
                "Message": "YELLOW IN TRACK SECTOR 10",
                "Flag": "YELLOW",
                "Scope": "Sector",
                "Sector": 10,
                "Category": "Flag",
            })
        px, py = state.normalizer.point_at_progress(prog)
        state.ingest_frame(
            ReplayFrame(
                session_time=float(sec),
                timestamp=datetime.now(timezone.utc),
                positions=[CarPositionTick(driver_number=12, x=px, y=py, progress=prog)],
                telemetry=[TelemetryTick(driver_number=12, speed=spd, rpm=11000, throttle=100, brake=0, gear=6, drs=0)],
                weather=WeatherTick(track_temperature=temp, air_temperature=24.0, humidity=72.0),
            )
        )
        buf.capture_tick(now_ts=t, force_all=True)

    # Now live time is t=1019.0 (Yellow Flag IS active live, track temp 26.5, prog 0.43).
    # Switch delay to 12.0s -> target timestamp = 1007.0 (3 seconds BEFORE Yellow Flag!).
    status = buf.set_delay(12.0, now_ts=1019.0)
    assert status["delay_seconds"] == 12.0
    assert status["is_buffering"] is False
    assert status["buffered_seconds"] == 19.0

    pos = buf.get_positions(now_ts=1019.0)
    tel = buf.get_telemetry(now_ts=1019.0)
    wx = buf.get_weather(now_ts=1019.0)
    rc_time, rc_msgs = buf.get_race_control(now_ts=1019.0)

    # All streams must reflect t=1007.0 (sec=7): NO spoiler Yellow Flag yet!
    ant_pos = next(p for p in pos["positions"] if p["driver_number"] == 12)
    assert ant_pos["progress"] == pytest.approx(0.05 + 7 * 0.02, abs=0.015)
    assert ant_pos["speed"] == 200 + 7 * 5
    assert tel["track_status"]["state"] == "NORMAL"
    assert tel["session_remaining_seconds"] == 3600 - 7
    assert wx["track_temperature"] == 28.0
    assert rc_time == 7.0
    assert len(rc_msgs) == 0

    # Reduce delay dynamically to 5.0s -> target timestamp = 1014.0 (4 seconds AFTER Yellow Flag!)
    buf.set_delay(5.0, now_ts=1019.0)
    pos2 = buf.get_positions(now_ts=1019.0)
    tel2 = buf.get_telemetry(now_ts=1019.0)
    wx2 = buf.get_weather(now_ts=1019.0)
    _, rc_msgs2 = buf.get_race_control(now_ts=1019.0)

    ant_pos2 = next(p for p in pos2["positions"] if p["driver_number"] == 12)
    assert ant_pos2["progress"] == pytest.approx(0.05 + 14 * 0.02, abs=0.015)
    assert tel2["track_status"]["state"] == "YELLOW"
    assert tel2["session_remaining_seconds"] == 3600 - 14
    assert wx2["track_temperature"] == 26.5
    assert len(rc_msgs2) == 1

    # Requesting 40s delay when only 19s buffered -> is_buffering=True and holds earliest frame (sec=0)
    warm_status = buf.set_delay(40.0, now_ts=1019.0)
    assert warm_status["is_buffering"] is True
    tel_hold = buf.get_telemetry(now_ts=1019.0)
    assert tel_hold["session_time"] == 0.0


def test_delay_buffer_clamps_to_60s_and_evicts_old_entries():
    state = _make_state()
    buf = LiveDelayBuffer(state, max_delay_seconds=60.0, delay_seconds=0.0, enabled=True)

    # Simulate 90 seconds of captures
    for sec in range(90):
        buf.capture_tick(now_ts=2000.0 + sec, force_all=True)

    # Delay clamps at max_delay_seconds (60.0s)
    status = buf.set_delay(120.0, now_ts=2089.0)
    assert status["delay_seconds"] == 60.0
    assert status["max_delay_seconds"] == 60.0
    assert status["buffered_seconds"] == 60.0
    # Old entries beyond max_delay + 5s margin should be evicted
    assert len(buf._positions) <= 67


def test_api_routes_delay_control_and_disabled_mode():
    # 1. Enabled mode (default)
    state = _make_state()
    app = create_app(session_state=state, enable_delay_buffer=True, max_delay_seconds=60.0)
    with TestClient(app) as client:
        r = client.get("/v1/stream/delay")
        assert r.status_code == 200
        data = r.json()
        assert data["enabled"] is True
        assert data["delay_seconds"] == 0.0
        assert data["max_delay_seconds"] == 60.0

        r2 = client.post("/v1/stream/delay", json={"delay_seconds": 25.5})
        assert r2.status_code == 200
        assert r2.json()["delay_seconds"] == 25.5

        # Reset back to 0 (disabled/live)
        r3 = client.post("/v1/stream/delay", json={"delay_seconds": 0.0})
        assert r3.status_code == 200
        assert r3.json()["delay_seconds"] == 0.0

    # 2. Completely disabled mode (--no-delay-buffer)
    app_disabled = create_app(session_state=state, enable_delay_buffer=False)
    with TestClient(app_disabled) as client:
        assert app_disabled.state.delay_buffer is None
        r = client.get("/v1/stream/delay")
        assert r.status_code == 200
        assert r.json()["enabled"] is False
        assert r.json()["delay_seconds"] == 0.0

        # Trying to set delay when disabled stays 0.0 & enabled=False
        r_post = client.post("/v1/stream/delay", json={"delay_seconds": 30.0})
        assert r_post.status_code == 200
        assert r_post.json()["enabled"] is False
        assert r_post.json()["delay_seconds"] == 0.0

        # Live endpoints still work directly without delay buffer
        assert client.get("/v1/telemetry/live").status_code == 200
        assert client.get("/v1/weather/current").status_code == 200
        assert client.get("/v1/session/current").status_code == 200
        assert client.get("/v1/session/race-control").status_code == 200


def test_websocket_and_rest_serve_delayed_snapshots():
    state = _make_state()
    buf = LiveDelayBuffer(state, max_delay_seconds=60.0, delay_seconds=0.0, enabled=True)
    app = create_app(session_state=state, delay_buffer=buf)

    import time
    now = time.monotonic()

    # Frame A (10 seconds ago): speed 210, track clear
    px0, py0 = state.normalizer.point_at_progress(0.15)
    state.ingest_frame(
        ReplayFrame(
            session_time=100.0,
            timestamp=datetime.now(timezone.utc),
            positions=[CarPositionTick(driver_number=12, x=px0, y=py0, progress=0.15)],
            telemetry=[TelemetryTick(driver_number=12, speed=210, rpm=10500, throttle=90, brake=0, gear=6, drs=0)],
            weather=WeatherTick(track_temperature=29.0, air_temperature=25.0, humidity=60.0),
        )
    )
    buf.capture_tick(now_ts=now - 10.0, force_all=True)

    # Frame B (now): speed 320, SAFETY CAR deployed
    px1, py1 = state.normalizer.point_at_progress(0.45)
    state.add_race_control_message({
        "Message": "SAFETY CAR DEPLOYED",
        "Flag": "YELLOW",
        "Category": "SafetyCar",
    })
    state.ingest_frame(
        ReplayFrame(
            session_time=110.0,
            timestamp=datetime.now(timezone.utc),
            positions=[CarPositionTick(driver_number=12, x=px1, y=py1, progress=0.45)],
            telemetry=[TelemetryTick(driver_number=12, speed=320, rpm=12000, throttle=100, brake=0, gear=8, drs=1)],
            weather=WeatherTick(track_temperature=27.0, air_temperature=24.0, humidity=65.0),
        )
    )
    buf.capture_tick(now_ts=now, force_all=True)

    # Don't enter TestClient lifespan (which starts real-time recorder) so our synthetic timestamps stay exact
    client = TestClient(app)

    # Delay = 8s -> should receive Frame A (speed 210, NORMAL track, temp 29.0) across WS + REST!
    r_set = client.post("/v1/stream/delay", json={"delay_seconds": 8.0})
    assert r_set.status_code == 200
    assert r_set.json()["delay_seconds"] == 8.0

    with client.websocket_connect("/v1/stream/positions?interval=0.05") as ws:
        msg = ws.receive_json()
        ant = next(p for p in msg["positions"] if p["driver_number"] == 12)
        assert ant["speed"] == 210

    assert client.get("/v1/telemetry/live").json()["track_status"]["state"] == "NORMAL"
    assert client.get("/v1/weather/current").json()["track_temperature"] == 29.0
    assert client.get("/v1/session/race-control").json()["total_messages"] == 0

    # Disable delay (0s) -> immediately jumps back to Frame B (speed 320, SC deployed, temp 27.0)!
    client.post("/v1/stream/delay", json={"delay_seconds": 0.0})
    with client.websocket_connect("/v1/stream/positions?interval=0.05") as ws:
        msg_live = ws.receive_json()
        ant_live = next(p for p in msg_live["positions"] if p["driver_number"] == 12)
        assert ant_live["speed"] == 320
    assert client.get("/v1/telemetry/live").json()["track_status"]["state"] == "SC"
    assert client.get("/v1/weather/current").json()["track_temperature"] == 27.0
    assert client.get("/v1/session/race-control").json()["total_messages"] == 1

