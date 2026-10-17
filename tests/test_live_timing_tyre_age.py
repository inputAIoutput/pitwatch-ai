import pytest
from pitwatch.state.session import LiveSessionState
from pitwatch.state.driver import TyreCompound

def test_telemetry_snapshot_includes_tyre_age_and_intervals():
    state = LiveSessionState(session_key=11388, circuit_name="Marina Bay", year=2026)
    
    # Pre-populate drivers
    state.load_drivers([
        {"driver_number": 3, "name_acronym": "VER", "team_name": "Red Bull Racing", "team_colour": "3671C6"},
        {"driver_number": 16, "name_acronym": "LEC", "team_name": "Ferrari", "team_colour": "E80020"},
    ])
    
    # Pre-populate stints
    state.load_stints([
        {"driver_number": 3, "stint_number": 1, "lap_start": 1, "compound": "MEDIUM", "tyre_age_at_start": 4},
        {"driver_number": 16, "stint_number": 1, "lap_start": 1, "compound": "HARD", "tyre_age_at_start": 1},
    ])
    
    # Update intervals
    state.drivers[3].current_position = 1
    state.drivers[3].gap_to_leader = 0.0
    state.drivers[3].interval_ahead = 0.0
    state.drivers[16].current_position = 2
    state.drivers[16].gap_to_leader = 1.482
    state.drivers[16].interval_ahead = 1.482
    
    snapshot = state.get_live_telemetry_snapshot()
    assert "vehicles" in snapshot
    assert len(snapshot["vehicles"]) == 2
    
    v_ver = next(v for v in snapshot["vehicles"] if v["driver_number"] == 3)
    v_lec = next(v for v in snapshot["vehicles"] if v["driver_number"] == 16)
    
    assert "tyre_age" in v_ver
    assert v_ver["tyre_age"] == 4
    assert v_lec["tyre_age"] == 1
    assert v_lec["gap_to_leader"] == 1.482
    assert v_lec["interval_ahead_formatted"] == "+1.482"
