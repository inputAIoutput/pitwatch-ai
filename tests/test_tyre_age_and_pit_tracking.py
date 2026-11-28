from datetime import datetime, timezone
import json
from pathlib import Path
import pytest

from pitwatch.models.frame import CarPositionTick, ReplayFrame
from pitwatch.state.session import LiveSessionState


def test_per_driver_tyre_age_and_stint_transition_independent_of_leader():
    """Verify tyre age, compound, and pit stops update individually per driver,
    and do not jump prematurely when P1 crosses the finish line or while in pit lane."""
    state = LiveSessionState(session_key=11412, circuit_name="Interlagos", year=2026)
    state.load_drivers([
        {"driver_number": 12, "name_acronym": "ANT", "team_name": "Mercedes", "team_colour": "00D7B6"},
        {"driver_number": 44, "name_acronym": "HAM", "team_name": "Ferrari", "team_colour": "ED1131"},
    ])
    state.load_stints([
        {"driver_number": 12, "stint_number": 1, "lap_start": 1, "lap_end": 17, "compound": "INTERMEDIATE", "tyre_age_at_start": 0},
        {"driver_number": 44, "stint_number": 1, "lap_start": 1, "lap_end": 14, "compound": "INTERMEDIATE", "tyre_age_at_start": 0},
        {"driver_number": 44, "stint_number": 2, "lap_start": 15, "lap_end": 38, "compound": "SOFT", "tyre_age_at_start": 0},
    ])
    state.load_laps([
        {"driver_number": 12, "lap_number": 14, "date_start": "2026-11-08T17:22:10.792000+00:00", "lap_duration": 87.523},
        {"driver_number": 12, "lap_number": 15, "date_start": "2026-11-08T17:23:38.323000+00:00", "lap_duration": 86.206},
        {"driver_number": 44, "lap_number": 13, "date_start": "2026-11-08T17:21:17.979000+00:00", "lap_duration": 89.148},
        {"driver_number": 44, "lap_number": 14, "date_start": "2026-11-08T17:22:47.206000+00:00", "lap_duration": 93.849},
        {"driver_number": 44, "lap_number": 15, "date_start": "2026-11-08T17:24:20.855000+00:00", "lap_duration": 107.121},
    ])
    state.load_pits([
        {
            "driver_number": 44,
            "lap_number": 14,
            "date": "2026-11-08T17:24:42.449000+00:00",
            "lane_duration": 24.394,
            "pit_duration": 24.394,
            "stop_duration": 2.5,
        }
    ])

    # 1. At 17:23:45 -> ANT has already finished Lap 14 (now on Lap 15 -> 14L),
    # while HAM is still on Lap 14 (13L, INTERMEDIATE, 0 stops, not in pit).
    state.ingest_frame(
        ReplayFrame(
            session_time=1223.0,
            timestamp=datetime.fromisoformat("2026-11-08T17:23:45.000000+00:00"),
            positions=[
                CarPositionTick(driver_number=12, x=0.0, y=0.0, progress=0.08),
                CarPositionTick(driver_number=44, x=0.0, y=0.0, progress=0.62),
            ],
        )
    )
    ant = state.drivers[12]
    ham = state.drivers[44]
    assert ant.current_lap == 15
    assert ant.tyre_age_laps == 14
    assert ham.current_lap == 14
    assert ham.tyre_age_laps == 13
    assert ham.current_compound.value == "INTERMEDIATE"
    assert ham.pit_stops == 0
    assert ham.in_pit is False

    # 2. At 17:24:25 -> HAM has entered pit lane (17:24:18.055) and crossed S/F inside pit lane (17:24:21.055),
    # still driving pit lane (exits at 17:24:42.449). Must report in_pit=True and NOT switch to SOFT yet!
    state.ingest_frame(
        ReplayFrame(
            session_time=1263.0,
            timestamp=datetime.fromisoformat("2026-11-08T17:24:25.000000+00:00"),
            positions=[
                CarPositionTick(driver_number=12, x=0.0, y=0.0, progress=0.54),
                CarPositionTick(driver_number=44, x=0.0, y=0.0, progress=0.01),
            ],
        )
    )
    assert ham.in_pit is True
    assert ham.current_compound.value == "INTERMEDIATE"
    assert ham.pit_stops == 0
    assert ham.last_pit_duration is None

    # 3. At 17:24:45 -> HAM has exited pit lane (17:24:42.449): pit drive finished!
    # Now in_pit=False, SOFT activated, tyre_age_laps=0, pit_stops=1, last_pit_duration=24.394 recorded.
    state.ingest_frame(
        ReplayFrame(
            session_time=1283.0,
            timestamp=datetime.fromisoformat("2026-11-08T17:24:45.000000+00:00"),
            positions=[
                CarPositionTick(driver_number=12, x=0.0, y=0.0, progress=0.77),
                CarPositionTick(driver_number=44, x=0.0, y=0.0, progress=0.05),
            ],
        )
    )
    assert ham.in_pit is False
    assert ham.current_compound.value == "SOFT"
    assert ham.tyre_age_laps == 0
    assert ham.pit_stops == 1
    assert ham.last_pit_duration == pytest.approx(24.394, abs=0.001)
    assert ham.last_pit_stop_duration == pytest.approx(2.5, abs=0.001)
    assert ham.last_pit_lap == 14
    assert ham.seconds_since_last_pit == pytest.approx(2.55, abs=0.1)


def test_post_pit_exit_interval_bridge():
    """Verify that immediately after pit exit (before OpenF1 emits next sector interval),
    interval_ahead and gap_to_leader reflect actual on-track position rather than stale pre-pit gap."""
    state = LiveSessionState(session_key=11412, circuit_name="Interlagos", year=2026)
    state.load_drivers([
        {"driver_number": 12, "name_acronym": "ANT", "team_name": "Mercedes"},
        {"driver_number": 51, "name_acronym": "CAM", "team_name": "Haas F1 Team"},
        {"driver_number": 44, "name_acronym": "HAM", "team_name": "Ferrari"},
    ])
    state.load_positions([
        {"driver_number": 12, "position": 1, "date": "2026-11-08T17:24:00+00:00"},
        {"driver_number": 51, "position": 19, "date": "2026-11-08T17:24:00+00:00"},
        {"driver_number": 44, "position": 14, "date": "2026-11-08T17:24:00+00:00"},
        {"driver_number": 44, "position": 20, "date": "2026-11-08T17:24:35+00:00"},
    ])
    state.load_intervals([
        {"driver_number": 12, "gap_to_leader": 0.0, "interval": 0.0, "date": "2026-11-08T17:24:35+00:00"},
        {"driver_number": 51, "gap_to_leader": 51.798, "interval": 2.637, "date": "2026-11-08T17:24:35+00:00"},
        {"driver_number": 44, "gap_to_leader": 37.880, "interval": 1.193, "date": "2026-11-08T17:24:12+00:00"},
    ])
    state.load_pits([
        {
            "driver_number": 44,
            "lap_number": 14,
            "date": "2026-11-08T17:24:42.449000+00:00",
            "lane_duration": 24.394,
            "pit_duration": 24.394,
            "stop_duration": 2.5,
        }
    ])

    state.ingest_frame(
        ReplayFrame(
            session_time=1283.0,
            timestamp=datetime.fromisoformat("2026-11-08T17:24:45.000000+00:00"),
            positions=[
                CarPositionTick(driver_number=12, x=0.0, y=0.0, progress=0.77),
                CarPositionTick(driver_number=51, x=0.0, y=0.0, progress=0.17),
                CarPositionTick(driver_number=44, x=0.0, y=0.0, progress=0.05),
            ],
        )
    )
    snap = state.get_live_telemetry_snapshot()
    v_ham = next(v for v in snap["vehicles"] if v["driver_number"] == 44)
    # 0.12 lap * 90s = ~10.8s behind CAM (NOT stale pre-pit 1.193s!)
    assert v_ham["interval_ahead"] > 5.0
    assert v_ham["gap_to_leader"] > 55.0
    assert v_ham["last_pit_duration"] == pytest.approx(24.394, abs=0.001)


def test_five_lap_tyre_degradation_and_sc_filtering():
    """Verify 5-lap rolling pace delta & linear regression slope classify FAST, STABLE, SLOWER, CLIFF
    while filtering out Safety Car / VSC / pit anomaly laps."""
    state = LiveSessionState(session_key=11412, circuit_name="Interlagos", year=2026)
    state.load_drivers([
        {"driver_number": 63, "name_acronym": "RUS", "team_name": "Mercedes"},
        {"driver_number": 1, "name_acronym": "NOR", "team_name": "McLaren"},
        {"driver_number": 12, "name_acronym": "ANT", "team_name": "Mercedes"},
    ])
    state.load_stints([
        {"driver_number": 63, "stint_number": 1, "lap_start": 1, "lap_end": 20, "compound": "SOFT"},
        {"driver_number": 1, "stint_number": 1, "lap_start": 1, "lap_end": 20, "compound": "SOFT"},
        {"driver_number": 12, "stint_number": 1, "lap_start": 1, "lap_end": 20, "compound": "SOFT"},
    ])
    state.load_race_control([
        {"lap_number": 5, "date": "2026-11-08T17:10:00+00:00", "flag": "DOUBLE YELLOW", "message": "VIRTUAL SAFETY CAR DEPLOYED"},
    ])
    # RUS: getting faster over 5 clean laps, with lap 5 being a VSC lap (105.0s) that must be filtered out!
    # NOR: stable pace (~80.0s)
    # ANT: degrading / slower pace (+0.20s/lap)
    laps_data = []
    rus_times = [(2, 81.2), (3, 80.8), (4, 80.5), (5, 105.0), (6, 80.2), (7, 79.9)]
    nor_times = [(2, 80.00), (3, 80.02), (4, 79.99), (5, 80.01), (6, 80.03)]
    ant_times = [(2, 80.00), (3, 80.18), (4, 80.36), (5, 80.55), (6, 80.75)]
    base_ts = datetime.fromisoformat("2026-11-08T17:05:00+00:00").timestamp()
    for drv, series in ((63, rus_times), (1, nor_times), (12, ant_times)):
        t_cursor = base_ts
        for l_num, dur in series:
            laps_data.append({
                "driver_number": drv,
                "lap_number": l_num,
                "date_start": datetime.fromtimestamp(t_cursor, tz=timezone.utc).isoformat(),
                "lap_duration": dur,
            })
            t_cursor += dur
    state.load_laps(laps_data)

    state.ingest_frame(
        ReplayFrame(
            session_time=600.0,
            timestamp=datetime.fromtimestamp(base_ts + 600.0, tz=timezone.utc),
            positions=[
                CarPositionTick(driver_number=63, x=0.0, y=0.0, progress=0.5),
                CarPositionTick(driver_number=1, x=0.0, y=0.0, progress=0.4),
                CarPositionTick(driver_number=12, x=0.0, y=0.0, progress=0.3),
            ],
        )
    )
    snap = {v["driver_number"]: v for v in state.get_live_telemetry_snapshot()["vehicles"]}
    assert snap[63]["tyre_deg_status"] == "FAST"
    assert snap[63]["tyre_sc_filtered"] is True
    assert snap[63]["tyre_deg_rate"] < -0.20

    assert snap[1]["tyre_deg_status"] == "STABLE"
    assert abs(snap[1]["tyre_deg_rate"]) < 0.05

    assert snap[12]["tyre_deg_status"] == "SLOWER"
    assert snap[12]["tyre_deg_rate"] > 0.15


def test_live_signalr_stream_tyre_age_pit_duration_and_degradation():
    """Verify that live SignalR packets (LapCount, TimingData, TimingAppData, RaceControlMessages)
    track per-driver tyre age, pit entry/exit duration, post-pit timer, and 5-lap pace degradation."""
    state = LiveSessionState(session_key=11731, circuit_name="Interlagos", year=2026)
    state.register_driver(12, "ANT")
    state.register_driver(44, "HAM")

    # Initial tyres via TimingAppData
    state.update_timing_app_data({
        "Lines": {
            "12": {"Stints": {"0": {"Compound": "INTERMEDIATE", "TotalLaps": 13}}},
            "44": {"Stints": {"0": {"Compound": "INTERMEDIATE", "TotalLaps": 13}}},
        }
    })
    state.update_timing_line("12", {"NumberOfLaps": 14, "Position": "1", "GapToLeader": "LEADER"})
    state.update_timing_line("44", {"NumberOfLaps": 14, "Position": "14", "GapToLeader": "+37.000"})

    # 1. Leader ANT crosses into Lap 15 (LapCount topic + ANT TimingData line).
    # HAM is still on Lap 14 -> HAM tyre_age_laps must stay 13!
    state.update_lap_count({"CurrentLap": 15, "TotalLaps": 71})
    state.update_timing_line("12", {"NumberOfLaps": 15, "LastLapTime": "1:27.500"})
    assert state.drivers[12].tyre_age_laps == 14
    assert state.drivers[44].tyre_age_laps == 13
    assert state.drivers[44].current_compound.value == "INTERMEDIATE"

    # 2. HAM enters pit lane at session_time=100.0s, exits at session_time=124.4s
    state.current_session_time = 100.0
    state.update_timing_line("44", {"InPit": True})
    assert state.drivers[44].in_pit is True

    state.current_session_time = 124.4
    state.update_timing_line("44", {"InPit": False, "PitOut": True, "NumberOfPitStops": 1})
    state.update_timing_app_data({
        "Lines": {
            "44": {"Stints": {"1": {"Compound": "SOFT", "TotalLaps": 0}}},
        }
    })
    assert state.drivers[44].in_pit is False
    assert state.drivers[44].pit_stops == 1
    assert state.drivers[44].current_compound.value == "SOFT"
    assert state.drivers[44].tyre_age_laps == 0
    assert state.drivers[44].last_pit_duration == pytest.approx(24.4, abs=0.01)
    assert state.drivers[44].seconds_since_last_pit == 0.0

    # 3. Advance frame without new TimingData for HAM -> seconds_since_last_pit must tick forward
    state.ingest_frame(ReplayFrame(session_time=130.0, timestamp=datetime.now(timezone.utc)))
    assert state.drivers[44].seconds_since_last_pit == pytest.approx(5.6, abs=0.05)

    # 4. Feed 5 clean laps + 1 VSC lap + duplicate micro-update for HAM in stint 2 via live TimingData
    live_stint_laps = [
        (16, "1:21.000", False),
        (17, "1:20.600", False),
        (18, "1:42.000", True),   # VSC lap -> must be filtered!
        (19, "1:20.200", False),
        (20, "1:19.800", False),
    ]
    for lap_no, lap_str, is_vsc in live_stint_laps:
        if is_vsc:
            state.add_race_control_message({"Lap": lap_no, "Flag": "DOUBLE YELLOW", "Message": "VIRTUAL SAFETY CAR DEPLOYED"})
        state.update_timing_line("44", {"NumberOfLaps": lap_no, "LastLapTime": lap_str})
        # Duplicate micro-update on same lap must not pollute 5-lap window
        state.update_timing_line("44", {"LastLapTime": lap_str})

    snap = {v["driver_number"]: v for v in state.get_live_telemetry_snapshot()["vehicles"]}
    assert snap[44]["tyre_deg_status"] == "FAST"
    assert snap[44]["tyre_sc_filtered"] is True
    assert snap[44]["tyre_deg_rate"] < -0.25
    assert snap[44]["tyre_clean_laps_in_window"] == 4


def test_live_openf1_position_merge_preserves_other_drivers():
    """Verify incremental live position polling (merge=True) does not wipe out other drivers' positions."""
    state = LiveSessionState(session_key=11412, circuit_name="Interlagos", year=2026)
    state.load_drivers([
        {"driver_number": 12, "name_acronym": "ANT"},
        {"driver_number": 1, "name_acronym": "NOR"},
        {"driver_number": 44, "name_acronym": "HAM"},
    ])
    state.load_positions([
        {"driver_number": 12, "position": 1, "date": "2026-11-08T17:00:00+00:00"},
        {"driver_number": 1, "position": 2, "date": "2026-11-08T17:00:00+00:00"},
        {"driver_number": 44, "position": 3, "date": "2026-11-08T17:00:00+00:00"},
    ])
    # Delta poll where only NOR and HAM swapped positions
    state.load_positions([
        {"driver_number": 44, "position": 2, "date": "2026-11-08T17:05:00+00:00"},
        {"driver_number": 1, "position": 3, "date": "2026-11-08T17:05:00+00:00"},
    ], merge=True)

    assert 12 in state.positions_by_driver
    assert len(state.positions_by_driver[12]) == 1
    assert state.drivers[44].current_position == 2
    assert state.drivers[1].current_position == 3


