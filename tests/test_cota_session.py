import json
from pathlib import Path
import pytest
from pitwatch.state.session import LiveSessionState
from pitwatch.state.geometry import CoordinateNormalizer
from pitwatch.cli import parse_args

def test_cota_cache_files_exist_and_load():
    cache_dir = Path("data/cache/openf1")
    assert (cache_dir / "drivers_session_key-11389.json").exists()
    assert (cache_dir / "position_session_key-11389.json").exists()
    assert (cache_dir / "laps_session_key-11389.json").exists()
    assert (cache_dir / "weather_session_key-11389.json").exists()

    assert (cache_dir / "drivers_session_key-11390.json").exists()
    assert (cache_dir / "position_session_key-11390.json").exists()
    assert (cache_dir / "laps_session_key-11390.json").exists()
    assert (cache_dir / "weather_session_key-11390.json").exists()

    state = LiveSessionState(session_key=11389, circuit_name="Circuit of the Americas", year=2026)
    with open(cache_dir / "drivers_session_key-11389.json", "r", encoding="utf-8") as f:
        state.load_drivers(json.load(f))
    with open(cache_dir / "position_session_key-11389.json", "r", encoding="utf-8") as f:
        state.load_positions(json.load(f))

    assert len(state.drivers) >= 20
    # Norris (#1) and Verstappen (#3) should be present
    assert 1 in state.drivers
    assert 3 in state.drivers
    assert state.drivers[1].driver_code == "NOR"
    assert state.drivers[3].driver_code == "VER"

def test_cota_cli_arg_resolution():
    args = parse_args(["--session", "11389", "--frames", "5"])
    assert args.session == 11389
    assert args.frames == 5

    args_race = parse_args(["--race", "cota"])
    assert args_race.race == "cota"
