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
        from pathlib import Path
        default_state = LiveSessionState(session_key=11388, circuit_name="Marina Bay Street Circuit", year=2026)
        for cache_name, loader in [
            ("drivers_session_key-11388.json", default_state.load_drivers),
            ("stints_session_key-11388.json", default_state.load_stints),
            ("position_session_key-11388.json", default_state.load_positions),
            ("intervals_session_key-11388.json", default_state.load_intervals),
        ]:
            cache_file = Path("data/cache/openf1") / cache_name
            if cache_file.exists():
                try:
                    with open(cache_file, "r", encoding="utf-8") as f:
                        loader(json.load(f))
                except Exception:
                    pass
        weather_file = Path("data/cache/openf1/weather_session_key-11388.json")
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
