from typing import Any, Optional
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pitwatch.api.routes import session, telemetry, stream, weather, strategy, replay, calendar
from pitwatch.state.session import LiveSessionState


def create_app(
    session_state: Optional[LiveSessionState] = None,
    playback_source: Optional[Any] = None,
) -> FastAPI:
    app = FastAPI(
        title="PitWatch AI Intelligence API",
        version="0.1.0",
        description="Real-time multimodal ingestion and intelligence API for Formula 1.",
    )

    # Allow frontend clients to connect locally
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Attach LiveSessionState
    if session_state is None:
        import json
        # Prefer COTA 11389 (latest practice session) if cached, otherwise 11388
        cota_cached = (Path("data/cache/openf1") / "drivers_session_key-11389.json").exists()
        active_key = 11389 if cota_cached else 11388
        active_circuit = "Circuit of the Americas" if cota_cached else "Marina Bay Street Circuit"
        default_state = LiveSessionState(session_key=active_key, circuit_name=active_circuit, year=2026)
        for cache_name, loader in [
            (f"drivers_session_key-{active_key}.json", default_state.load_drivers),
            (f"stints_session_key-{active_key}.json", default_state.load_stints),
            (f"position_session_key-{active_key}.json", default_state.load_positions),
            (f"intervals_session_key-{active_key}.json", default_state.load_intervals),
            (f"laps_session_key-{active_key}.json", default_state.load_laps),
        ]:
            cache_file = Path("data/cache/openf1") / cache_name
            if cache_file.exists():
                try:
                    with open(cache_file, "r", encoding="utf-8") as f:
                        loader(json.load(f))
                except Exception:
                    pass
        weather_file = Path(f"data/cache/openf1/weather_session_key-{active_key}.json")
        if weather_file.exists():
            try:
                with open(weather_file, "r", encoding="utf-8") as f:
                    wdata = json.load(f)
                    if wdata:
                        from pitwatch.models.frame import WeatherTick
                        last_w = wdata[-1]
                        wtick = WeatherTick(
                            air_temperature=float(last_w.get("air_temperature", 31.0)),
                            track_temperature=float(last_w.get("track_temperature", 37.6)),
                            humidity=float(last_w.get("humidity", 74.0)),
                            rainfall=int(last_w.get("rainfall", 0)),
                            wind_speed=float(last_w.get("wind_speed", 2.2)),
                            wind_direction=int(last_w.get("wind_direction", 130)),
                        )
                        default_state.weather = wtick
                        default_state.weather_evaluator.record_weather(wtick, 0.0)
            except Exception:
                pass
        app.state.session_state = default_state
    else:
        app.state.session_state = session_state

    app.state.playback_source = playback_source

    # Include routers
    app.include_router(session.router)
    app.include_router(telemetry.router)
    app.include_router(stream.router)
    app.include_router(weather.router)
    app.include_router(strategy.router)
    app.include_router(replay.router)
    app.include_router(calendar.router)

    return app
