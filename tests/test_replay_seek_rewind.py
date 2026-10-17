from datetime import datetime, timezone
import pytest
from pitwatch.models.frame import CarPositionTick, ReplayFrame, TelemetryTick
from pitwatch.ingestion.replay import HistoricalReplaySource
from pitwatch.state.session import LiveSessionState


def test_replay_seek_forward_and_backward_rewind():
    base_dt = datetime.now(timezone.utc)
    # Create 10 sequential frames spanning 100 seconds
    frames = []
    for i in range(10):
        t = i * 10.0
        dt = datetime.fromtimestamp(base_dt.timestamp() + t, tz=timezone.utc)
        pos = [CarPositionTick(driver_number=1, x=100.0 * (i + 1), y=200.0 * (i + 1), z=0.0, progress=0.1 * i)]
        tel = [TelemetryTick(driver_number=1, speed=100 + i * 10, rpm=10000, throttle=100, brake=0, gear=5, drs=0)]
        frames.append(ReplayFrame(session_time=t, timestamp=dt, positions=pos, telemetry=tel))

    source = HistoricalReplaySource(frames=frames, time_step=1.0)
    state = LiveSessionState(session_key=11388, circuit_name="Marina Bay Street Circuit")
    source.bind_state(state)

    # Initial frame
    assert state.current_session_time == 0.0

    # Seek forward to 60.0s (frame 6)
    source.seek_to(60.0)
    assert source._current_index == 6
    assert state.current_session_time == 60.0
    drv1 = state.drivers[1]
    assert drv1.latest_position.x == 700.0
    assert drv1.latest_telemetry.speed == 160

    # Seek backwards to 10.0s (frame 1)
    source.seek_to(10.0)
    assert source._current_index == 1
    assert state.current_session_time == 10.0
    assert drv1.latest_position.x == 200.0
    assert drv1.latest_telemetry.speed == 110

    # Seek to lap 1 (0.0s)
    source.lap_start_times[1] = 0.0
    source.seek_to_lap(1)
    assert source._current_index == 0
    assert state.current_session_time == 0.0
    assert drv1.latest_position.x == 100.0
