import pytest
from datetime import datetime, timezone
from pitwatch.ingestion.livef1_source import LiveF1Source
from pitwatch.state.session import LiveSessionState


def test_livef1_record_transformation():
    source = LiveF1Source(session_key=11731, driver_numbers=[1, 44])
    state = LiveSessionState(session_key=11731, circuit_name="Kuala Lumpur")
    state.load_drivers([
        {"driver_number": 1, "name_acronym": "VER", "team_name": "Red Bull Racing"},
        {"driver_number": 44, "name_acronym": "HAM", "team_name": "Ferrari"},
    ])
    source.bind_state(state)

    # Ingest sample LiveF1 parsed batches
    records = {
        "Position.z": [
            {"SessionKey": 11731, "DriverNo": "1", "Status": "OnTrack", "X": 4200.0, "Y": -2100.0, "Z": 5.0},
            {"SessionKey": 11731, "DriverNo": "44", "Status": "OnTrack", "X": 3900.0, "Y": -2050.0, "Z": 4.5},
            {"SessionKey": 11731, "DriverNo": "63", "Status": "OnTrack", "X": 3500.0, "Y": -2000.0, "Z": 4.0}, # should be filtered out
        ],
        "CarData.z": [
            {"SessionKey": 11731, "DriverNo": "1", "speed": 315, "rpm": 11900, "n_gear": 7, "throttle": 100, "brake": 0, "drs": 1},
            {"SessionKey": 11731, "DriverNo": "44", "speed": 310, "rpm": 11750, "n_gear": 7, "throttle": 98, "brake": 0, "drs": 1},
        ],
        "WeatherData": [
            {"SessionKey": 11731, "AirTemp": "32.4", "TrackTemp": "56.8", "Humidity": "52.0", "Pressure": "1012.3", "WindSpeed": "3.1", "WindDirection": "140", "Rainfall": "0"}
        ],
        "RaceControlMessages": [
            {"SessionKey": 11731, "Utc": "2026-10-04T07:05:00Z", "Category": "Flag", "Flag": "GREEN", "Message": "TRACK CLEAR", "Scope": "Track"}
        ],
        "TeamRadio": [
            {"SessionKey": 11731, "RacingNumber": "44", "Path": "https://livetiming.formula1.com/static/TeamRadio/HAM01_44.mp3", "Utc": "2026-10-04T07:06:00Z"}
        ]
    }

    frame = source.process_records_batch(records)
    assert frame is not None
    assert len(frame.positions) == 2 # 1 and 44, 63 filtered
    assert len(frame.telemetry) == 2
    assert frame.weather is not None
    assert frame.weather.track_temperature == 56.8
    assert frame.weather.air_temperature == 32.4

    # Verify state ingestion
    assert 1 in state.drivers
    assert state.drivers[1].latest_telemetry.speed == 315
    norm_pos = state.get_normalized_position(1)
    assert norm_pos is not None
    assert -1.0 <= norm_pos["x"] <= 1.0

    # Verify team radio ingestion
    assert hasattr(state, "team_radios")
    assert len(state.team_radios) == 1
    assert state.team_radios[0]["driver_number"] == 44
    assert "HAM01_44.mp3" in state.team_radios[0]["path"]


@pytest.mark.asyncio
async def test_livef1_stream_frames_generator():
    source = LiveF1Source(session_key=11731, driver_numbers=[1], poll_interval=0.01)
    state = LiveSessionState(session_key=11731, circuit_name="Kuala Lumpur")
    source.bind_state(state)

    # Queue mock records
    source.enqueue_batch({
        "Position.z": [{"SessionKey": 11731, "DriverNo": "1", "X": 100.0, "Y": 200.0}],
        "CarData.z": [{"SessionKey": 11731, "DriverNo": "1", "speed": 290, "n_gear": 6, "throttle": 95, "brake": 0, "drs": 0, "rpm": 11200}],
        "WeatherData": [{"SessionKey": 11731, "TrackTemp": "55.0", "AirTemp": "33.0", "Rainfall": "0"}],
    })

    frames = []
    async for frame in source.stream_frames():
        frames.append(frame)
        if len(frames) >= 1:
            source.stop()

    assert len(frames) == 1
    assert state.weather is not None
    assert state.weather.track_temperature == 55.0
    assert state.drivers[1].latest_telemetry.speed == 290


def test_livef1_auth_token_resolution(monkeypatch):
    # 1. Explicit token
    src1 = LiveF1Source(token="custom_token_123")
    assert src1.resolve_auth_token() == "custom_token_123"

    # 2. Environment variable
    monkeypatch.setenv("F1_TOKEN", "env_token_456")
    src2 = LiveF1Source()
    assert src2.resolve_auth_token() == "env_token_456"
    monkeypatch.delenv("F1_TOKEN")

    # 3. Cookie extraction
    cookie_sample = "loginSession=%7B%22data%22%3A%7B%22subscriptionToken%22%3A%22eyJhbGciOiJSUzI1NiJ9.abc.def%22%7D%7D; other=123"
    src3 = LiveF1Source(f1_cookie=cookie_sample)
    assert src3.resolve_auth_token() == "eyJhbGciOiJSUzI1NiJ9.abc.def"


def test_livef1_timing_data_and_lap_count_ingestion():
    source = LiveF1Source(session_key=11731)
    state = LiveSessionState(session_key=11731, circuit_name="Kuala Lumpur")
    source.bind_state(state)

    records = {
        "LapCount": [{"CurrentLap": 7, "TotalLaps": 55}],
        "TimingData": [
            {
                "Lines": {
                    "12": {
                        "Position": "1",
                        "GapToLeader": "LAP 7",
                        "IntervalToPositionAhead": {"Value": "LAP 7"},
                        "NumberOfLaps": 7,
                        "LastLapTime": {"Value": "1:50.297"},
                    },
                    "3": {
                        "Position": "2",
                        "GapToLeader": "",
                        "IntervalToPositionAhead": {"Value": "+2.438"},
                        "NumberOfLaps": 7,
                        "LastLapTime": {"Value": "1:50.519"},
                    },
                    "63": {
                        "Position": "3",
                        "GapToLeader": "+3.555",
                        "IntervalToPositionAhead": {"Value": "+1.117"},
                        "NumberOfLaps": 7,
                        "LastLapTime": {"Value": "1:51.320"},
                    },
                }
            }
        ],
    }

    frame = source.process_records_batch(records)
    assert frame is not None

    # Check state drivers
    assert state.current_lap == 7
    assert state.total_laps == 55

    # Check Antonelli P1
    ant = state.drivers[12]
    assert ant.current_position == 1
    assert ant.gap_to_leader == 0.0
    assert ant.interval_ahead == 0.0
    assert ant.last_lap_time == 110.297
    assert ant.current_lap == 7

    # Check Verstappen P2
    ver = state.drivers[3]
    assert ver.current_position == 2
    assert ver.interval_ahead == 2.438
    assert ver.gap_to_leader == 2.438
    assert ver.last_lap_time == 110.519
    assert ver.current_lap == 7

    # Check Russell P3
    rus = state.drivers[63]
    assert rus.current_position == 3
    assert rus.gap_to_leader == 3.555
    assert rus.interval_ahead == 1.117
    assert rus.last_lap_time == 111.32

    # Check session summary
    summary = state.get_session_summary()
    assert summary["current_lap"] == 7
    assert summary["total_laps"] == 55
    assert summary["drivers"][0]["driver_code"] == "ANT"
    assert summary["drivers"][0]["current_position"] == 1
    assert summary["drivers"][1]["driver_code"] == "VER"
    assert summary["drivers"][1]["current_position"] == 2
    assert summary["drivers"][1]["gap_to_leader"] == 2.438
    assert summary["drivers"][1]["interval_ahead"] == 2.438
    assert summary["drivers"][1]["last_lap_time"] == 110.519

    # Check live telemetry snapshot
    snap = state.get_live_telemetry_snapshot()
    assert snap["vehicles"][0]["driver_code"] == "ANT"
    assert snap["vehicles"][0]["position"] == 1
    assert snap["vehicles"][1]["driver_code"] == "VER"
    assert snap["vehicles"][1]["position"] == 2
    assert snap["vehicles"][1]["gap_to_leader"] == 2.438
    assert snap["vehicles"][1]["interval_ahead"] == 2.438


def test_livef1_race_control_and_track_status_lifecycle():
    source = LiveF1Source(session_key=11412, poll_interval=1.0)
    state = LiveSessionState(session_key=11412, circuit_name="Interlagos")
    source.bind_state(state)

    # 1. Live F1 SignalR emits incremental dict-based RaceControlMessages for Sector 1 Yellow + Sector 2 Double Yellow
    source.process_records_batch({
        "LapCount": [{"CurrentLap": 17, "TotalLaps": 71}],
        "RaceControlMessages": [
            {
                "Messages": {
                    "41": {
                        "Utc": "2026-11-08T17:28:00Z",
                        "Lap": 17,
                        "Category": "Flag",
                        "Flag": "YELLOW",
                        "Scope": "Sector",
                        "Sector": 1,
                        "Message": "YELLOW IN TRACK SECTOR 1",
                    },
                    "42": {
                        "Utc": "2026-11-08T17:28:00Z",
                        "Lap": 17,
                        "Category": "Flag",
                        "Flag": "DOUBLE YELLOW",
                        "Scope": "Sector",
                        "Sector": 2,
                        "Message": "DOUBLE YELLOW IN TRACK SECTOR 2",
                    },
                }
            }
        ],
    })

    ts1 = state.get_active_track_status()
    assert ts1["state"] == "DOUBLE_YELLOW"
    assert len(ts1["situations"]) == 2
    assert ts1["situations"][0]["flag"] == "DOUBLE_YELLOW"
    assert ts1["situations"][0]["turn_label"] == "T1–T2 SENNA S"
    assert ts1["situations"][1]["flag"] == "YELLOW"
    assert ts1["situations"][1]["turn_label"] == "T1 SENNA S (ENTRY)"

    # 2. Live F1 SignalR emits CLEAR for Sector 1 and Sector 2 -> transitions to GREEN_CLEAR
    source.process_records_batch({
        "RaceControlMessages": [
            {
                "Messages": {
                    "43": {
                        "Category": "Flag",
                        "Flag": "CLEAR",
                        "Scope": "Sector",
                        "Sector": 2,
                        "Message": "CLEAR IN TRACK SECTOR 2",
                    },
                    "44": {
                        "Category": "Flag",
                        "Flag": "CLEAR",
                        "Scope": "Sector",
                        "Sector": 1,
                        "Message": "CLEAR IN TRACK SECTOR 1",
                    },
                }
            }
        ]
    })

    ts2 = state.get_active_track_status()
    assert ts2["state"] == "GREEN_CLEAR"
    assert ts2["situations"] == []
    assert "T1–T2 SENNA S" in (ts2["cleared_summary"] or "")

    # 3. After >6 seconds of live session time with no new flags, returns to NORMAL
    for _ in range(8):
        source.process_records_batch({})
    ts3 = state.get_active_track_status()
    assert ts3["state"] == "NORMAL"
    assert ts3["situations"] == []

    # 4. Live F1 SignalR TrackStatus code "4" (SCDeployed) and "1" (AllClear)
    source.process_records_batch({
        "TrackStatus": [{"Status": "4", "Message": "SCDeployed"}]
    })
    ts4 = state.get_active_track_status()
    assert ts4["state"] == "SC"
    assert len(ts4["situations"]) == 1
    assert ts4["situations"][0]["flag"] == "SC"

    source.process_records_batch({
        "TrackStatus": [{"Status": "1", "Message": "AllClear"}]
    })
    ts5 = state.get_active_track_status()
    assert ts5["state"] == "GREEN_CLEAR"
    assert ts5["situations"] == []



