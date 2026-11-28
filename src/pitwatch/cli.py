import argparse
import asyncio
import sys
from pathlib import Path
import uvicorn

# Ensure src directory is on sys.path for direct script execution
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pitwatch.api.app import create_app
from pitwatch.ingestion.replay import HistoricalReplaySource
from pitwatch.ingestion.live import LiveOpenF1Source
from pitwatch.ingestion.livef1_source import LiveF1Source
from pitwatch.ingestion.openf1_client import OpenF1Client
from pitwatch.state.driver import F1_2026_GRID
from pitwatch.state.session import LiveSessionState


def parse_driver_arg(val: str):
    if "," in str(val):
        return str(val)
    try:
        return int(val)
    except ValueError:
        return val


def parse_args(args=None):
    parser = argparse.ArgumentParser(description="PitWatch AI Historical Replay CLI")
    parser.add_argument("--year", type=int, default=2026, help="Championship year")
    parser.add_argument("--round", type=int, default=12, help="Grand Prix round number")
    parser.add_argument("--session", type=int, default=None, help="OpenF1 session key (e.g. 9662 for Abu Dhabi, 9558 for Silverstone, 11731 for Sepang)")
    parser.add_argument("--race", type=str, default=None, help="Grand Prix / circuit name alias (e.g. 'abu dhabi', 'silverstone', 'sepang')")
    parser.add_argument("--live", action="store_true", help="Stream from live race session instead of historical replay")
    parser.add_argument("--speed", type=float, default=1.0, help="Playback speed multiplier (1x-10x)")
    parser.add_argument("--driver", type=parse_driver_arg, default=None, help="Driver number or comma-separated list of drivers (default: all for live/serve, 44 for replay)")
    parser.add_argument("--drivers", type=str, default=None, help="Comma-separated list of driver numbers (e.g. '44,1')")
    parser.add_argument("--frames", type=int, default=10, help="Number of frames to verify before stopping")
    parser.add_argument("--lap", type=int, default=1, help="Lap number to start replay from (default 1 for race start, 0 for pre-race garage)")
    parser.add_argument("--loop", action="store_true", help="Loop playback continuously upon reaching the end of the session")
    parser.add_argument("--start-session-time", type=float, default=None, help="Start replay directly at a specific session time in seconds (e.g. --start-session-time 900.0)")
    parser.add_argument("--serve", action="store_true", help="Launch FastAPI REST & WebSocket server alongside replay")
    parser.add_argument("--source", type=str, choices=["openf1", "livef1", "livetiming", "f1tv"], default="openf1", help="Ingestion engine backend: 'openf1' (REST), 'livef1' (SignalR), or 'livetiming'/'f1tv' (F1 TV archives)")
    parser.add_argument("--token", type=str, default=None, help="OpenF1 OAuth2 / Bearer access token for live session streaming")
    parser.add_argument("--f1-cookie", type=str, default=None, help="Formula 1 TV authenticated session cookie for LiveF1 SignalR stream")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="API server host")
    parser.add_argument("--port", type=int, default=8000, help="API server port")
    parser.add_argument("--delay", type=float, default=0.0, help="Initial TV broadcast sync delay in seconds (0-60, default: 0 = live)")
    parser.add_argument("--no-delay-buffer", action="store_true", help="Completely disable the TV sync delay ring buffer")
    return parser.parse_args(args)


async def run_server(app, host: str, port: int):
    config = uvicorn.Config(app=app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    await server.serve()


async def main():
    args = parse_args()
    client = OpenF1Client(api_token=args.token)

    session_key = 11420
    circuit_name = "Las Vegas"

    if args.session is not None:
        session_key = args.session
        if session_key == 9662:
            circuit_name = "Yas Marina Circuit"
        elif session_key in (11730, 11731):
            circuit_name = "Kuala Lumpur"
        elif session_key == 9558:
            circuit_name = "Silverstone"
        elif session_key == 9538:
            circuit_name = "Circuit de Monaco"
        elif session_key == 9598:
            circuit_name = "Autodromo Nazionale Monza"
        elif session_key in (9606, 11388):
            circuit_name = "Marina Bay Street Circuit"
        elif session_key in (11389, 11390, 11396):
            circuit_name = "Circuit of the Americas"
        elif session_key in (11405, 11406, 11407, 11408, 11412):
            circuit_name = "Interlagos"
        elif session_key in (11413, 11414, 11415, 11416, 11420):
            circuit_name = "Las Vegas"
        elif session_key in (11421, 11422, 11423, 11424, 11425):
            circuit_name = "Lusail"
        else:
            circuit_name = f"Session {session_key}"
    elif args.race is not None:
        clean_race = args.race.lower().strip()
        if "abu" in clean_race or "yas" in clean_race:
            session_key = 9662
            circuit_name = "Yas Marina Circuit"
        elif "sepang" in clean_race or "kuala" in clean_race or "malaysia" in clean_race:
            session_key = 11731
            circuit_name = "Kuala Lumpur"
        elif "silverstone" in clean_race:
            session_key = 9558
            circuit_name = "Silverstone"
        elif "monaco" in clean_race:
            session_key = 9538
            circuit_name = "Circuit de Monaco"
        elif "monza" in clean_race:
            session_key = 9598
            circuit_name = "Autodromo Nazionale Monza"
        elif "singapore" in clean_race or "marina" in clean_race:
            session_key = 11388 if args.year == 2026 else 9606
            circuit_name = "Marina Bay Street Circuit"
        elif "austin" in clean_race or "cota" in clean_race or "americas" in clean_race or "united states" in clean_race:
            session_key = 11396 if args.live else 11389
            circuit_name = "Circuit of the Americas"
        elif "brazil" in clean_race or "interlagos" in clean_race or "sao paulo" in clean_race or "são paulo" in clean_race:
            session_key = 11412
            circuit_name = "Interlagos"
        elif "vegas" in clean_race:
            session_key = 11415
            circuit_name = "Las Vegas"
        elif "qatar" in clean_race or "lusail" in clean_race or "losail" in clean_race:
            session_key = 11422
            circuit_name = "Lusail"
    elif args.round == 19:
        session_key = 11396 if args.live else 11389
        circuit_name = "Circuit of the Americas"
    elif args.round == 21:
        session_key = 11412
        circuit_name = "Interlagos"
    elif args.round == 22:
        session_key = 11415
        circuit_name = "Las Vegas"
    elif args.round == 24:
        session_key = 9662
        circuit_name = "Yas Marina Circuit"

    # Parse target drivers list upfront
    if args.drivers is not None:
        raw_drivers = str(args.drivers)
    elif args.driver is not None:
        raw_drivers = str(args.driver)
    else:
        raw_drivers = "all" if (args.live or args.serve) else "44"

    if raw_drivers.strip().lower() in ("all", "grid", "none"):
        target_drivers = None
    elif "," in raw_drivers:
        target_drivers = [int(d.strip()) for d in raw_drivers.split(",") if d.strip().isdigit()]
    elif raw_drivers.strip().isdigit():
        target_drivers = [int(raw_drivers.strip())]
    else:
        target_drivers = None if args.live else [44]

    state = LiveSessionState(session_key=session_key, circuit_name=circuit_name, year=args.year)
    start_lap = args.lap if args.lap > 0 else None

    # Pre-populate driver metadata, tyre stints, and laps (skip OpenF1 REST in livef1 SignalR mode)
    try:
        if args.live and args.source == "livef1":
            raise RuntimeError("LiveF1 SignalR mode — drivers populated directly from live stream")
        drivers_raw = await client.get_drivers(session_key=session_key)
        # When serving live API endpoints or full grid, register all 22 drivers so Timing Tower has the full grid
        active_drvs = None if (args.serve or args.live) else target_drivers
        state.load_drivers(drivers_raw, active_driver_numbers=active_drvs)
        stints_raw = await client.get_stints(session_key=session_key)
        state.load_stints(stints_raw)
        try:
            pits_raw = await client.get_pit(session_key=session_key)
            if pits_raw:
                state.load_pits(pits_raw)
        except Exception:
            pass
        try:
            rcm_raw = await client.get_race_control(session_key=session_key)
            if rcm_raw:
                state.load_race_control(rcm_raw)
        except Exception:
            pass
        try:
            intervals_raw = await client.get_intervals(session_key=session_key)
            state.load_intervals(intervals_raw)
        except Exception:
            pass
        try:
            positions_raw = await client.get_positions(session_key=session_key)
            state.load_positions(positions_raw)
        except Exception:
            pass
        try:
            weather_raw = await client.get_weather(session_key=session_key)
            if weather_raw:
                latest_w = weather_raw[-1]
                from pitwatch.models.frame import WeatherTick
                wtick = WeatherTick(
                    air_temperature=float(latest_w.get("air_temperature", 30.0)),
                    track_temperature=float(latest_w.get("track_temperature", 35.0)),
                    humidity=float(latest_w.get("humidity", 70.0)),
                    rainfall=int(latest_w.get("rainfall", 0)),
                    wind_speed=float(latest_w.get("wind_speed", 2.0)),
                    wind_direction=int(latest_w.get("wind_direction", 0)),
                )
                state.weather = wtick
                state.weather_evaluator.record_weather(wtick, 0.0)
        except Exception:
            pass
        try:
            if target_drivers is None:
                all_laps = await client.get_laps(session_key=session_key)
                if all_laps:
                    state.load_laps(all_laps)
            else:
                for drv_id in target_drivers:
                    laps_raw = await client.get_laps(session_key=session_key, driver_number=drv_id)
                    state.load_laps(laps_raw)
        except Exception:
            for drv_id in (target_drivers or list(state.drivers.keys())):
                try:
                    laps_raw = await client.get_laps(session_key=session_key, driver_number=drv_id)
                    state.load_laps(laps_raw)
                except Exception:
                    pass
    except Exception as e:
        print(f"[PitWatch AI] Info: OpenF1 pre-population skipped ({e}).")
        if not (args.live and args.source == "livef1"):
            cached_drivers = Path("data/cache/openf1/drivers_session_key-11389.json")
            if cached_drivers.exists():
                import json
                try:
                    with open(cached_drivers, "r", encoding="utf-8") as f:
                        state.load_drivers(json.load(f), active_driver_numbers=target_drivers)
                except Exception:
                    pass
            if not state.drivers:
                GRID_2026 = [
                    {
                        "driver_number": num,
                        "name_acronym": d["code"],
                        "team_name": d["team"],
                        "team_colour": d["colour"],
                    }
                    for num, d in F1_2026_GRID.items()
                ]
                state.load_drivers(GRID_2026, active_driver_numbers=target_drivers)

    driver_str = "All Drivers" if target_drivers is None else ", ".join(f"#{d}" for d in target_drivers)

    if args.live:
        if args.source == "livef1":
            print(f"[PitWatch AI] Initializing LiveF1 SignalR Ingestion for Session {session_key} ({circuit_name}), Driver(s) {driver_str}...")
            source = LiveF1Source(
                session_key=session_key,
                driver_numbers=target_drivers,
                token=args.token,
                f1_cookie=args.f1_cookie,
                poll_interval=0.2,
            )
            source.bind_state(state)
        else:
            print(f"[PitWatch AI] Initializing Live OpenF1 Polling for Session {session_key} ({circuit_name}), Driver(s) {driver_str} (400ms cadence)...")
            source = LiveOpenF1Source(
                session_key=session_key,
                driver_numbers=target_drivers,
                client=client,
                poll_interval_seconds=0.4,
            )
            source.bind_state(state)
    else:
        lap_msg = f"Lap #{args.lap}" if args.lap > 0 else "Pre-Race"
        print(f"[PitWatch AI] Initializing Historical Replay for Session {session_key} ({circuit_name}), Year {args.year}, Driver(s) {driver_str} starting at {lap_msg} ({args.speed}x)...")

        if args.source in ("livetiming", "f1tv"):
            max_f = None if args.serve else (args.frames if args.frames > 0 else None)
            source = await HistoricalReplaySource.from_livetiming(
                session_key=session_key,
                driver_number=target_drivers,
                time_step=0.2,
                max_frames=max_f,
            )
        else:
            source = await HistoricalReplaySource.from_openf1(
                session_key=session_key,
                driver_number=target_drivers,
                client=client,
                time_step=0.2,
                start_lap=start_lap,
            )
        source.bind_state(state)
        if args.start_session_time is not None and hasattr(source, "seek_to"):
            source.seek_to(args.start_session_time)
            print(f"[PitWatch AI] Seeked replay to session_time={args.start_session_time}s.")
        source.controller.set_speed(args.speed)
        source.controller.play()

    if args.serve:
        enable_buf = not args.no_delay_buffer
        init_delay = max(0.0, min(60.0, float(args.delay))) if enable_buf else 0.0
        app = create_app(
            session_state=state,
            playback_source=source,
            enable_delay_buffer=enable_buf,
            initial_delay_seconds=init_delay,
            max_delay_seconds=60.0,
        )
        if not enable_buf:
            print("[PitWatch AI] TV sync delay buffer DISABLED (--no-delay-buffer). Streaming direct live state.")
        elif init_delay > 0.0:
            print(f"[PitWatch AI] TV sync delay buffer enabled (max 60s, initial delay={init_delay:.1f}s).")

        async def stream_background():
            try:
                if getattr(source, "is_live", False) or args.live:
                    async for _ in source.stream_frames():
                        pass
                else:
                    async for _ in source.stream_frames(loop=args.loop, keep_alive=True):
                        pass
                    frames_len = len(source.frames) if hasattr(source, "frames") else 0
                    print(f"[PitWatch AI] Historical replay reached end of session ({frames_len} frames processed).")
            except Exception as e:
                print(f"[PitWatch AI] [ERROR in stream]: {e}")

        # Run background replay and uvicorn concurrently
        print(f"[PitWatch AI] Starting FastAPI Server on http://{args.host}:{args.port}...")
        replay_task = asyncio.create_task(stream_background())
        try:
            await run_server(app, args.host, args.port)
        finally:
            if hasattr(source, "stop"):
                source.stop()
            replay_task.cancel()
            try:
                await replay_task
            except asyncio.CancelledError:
                pass
    else:
        count = 0
        async for frame in source.stream_frames():
            weather_str = f"{frame.weather.track_temperature} C" if frame.weather else "N/A"
            pos_strs = []
            drivers_to_show = target_drivers if target_drivers else list(state.drivers.keys())[:3]
            for d in drivers_to_show:
                norm_pos = state.get_normalized_position(d)
                if norm_pos:
                    pos_strs.append(f"#{d}: ({norm_pos['x']:.2f}, {norm_pos['y']:.2f}) prog={norm_pos['progress']:.2f}")
            coord_str = " | ".join(pos_strs) if pos_strs else "norm=N/A"
            print(
                f"[{frame.session_time:.1f}s] {coord_str} | "
                f"Telemetry: {len(frame.telemetry)} ticks | Weather: {weather_str}"
            )
            count += 1
            if count >= args.frames:
                break
        print(f"[PitWatch AI] Successfully verified {count} frames with normalized coordinates.")


if __name__ == "__main__":
    asyncio.run(main())
