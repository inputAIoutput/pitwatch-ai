import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pitwatch.api.delay_buffer import LiveDelayBuffer
from pitwatch.api.routes import session, telemetry, stream, weather, strategy, replay, calendar
from pitwatch.state.session import LiveSessionState


def create_app(
    session_state: Optional[LiveSessionState] = None,
    playback_source: Optional[Any] = None,
    delay_buffer: Optional[LiveDelayBuffer] = None,
    enable_delay_buffer: Optional[bool] = None,
    initial_delay_seconds: float = 0.0,
    max_delay_seconds: float = 60.0,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        buf = getattr(app_instance.state, "delay_buffer", None)
        if buf is not None and buf.enabled:
            buf.start()
        try:
            yield
        finally:
            if buf is not None:
                await buf.stop()

    app = FastAPI(
        title="PitWatch AI Intelligence API",
        version="0.1.0",
        description="Real-time multimodal ingestion and intelligence API for Formula 1.",
        lifespan=lifespan,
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
        # Prefer Las Vegas Race 11420 if cached, then Las Vegas P3 11415, Brazil Race 11412, Brazil P3 11407, COTA 11389
        vegas_race_cached = (Path("data/cache/openf1") / "drivers_session_key-11420.json").exists()
        vegas_p3_cached = (Path("data/cache/openf1") / "drivers_session_key-11415.json").exists()
        brazil_race_cached = (Path("data/cache/openf1") / "drivers_session_key-11412.json").exists()
        brazil_p3_cached = (Path("data/cache/openf1") / "drivers_session_key-11407.json").exists()
        cota_cached = (Path("data/cache/openf1") / "drivers_session_key-11389.json").exists()
        if vegas_race_cached:
            active_key = 11420
            active_circuit = "Las Vegas"
        elif vegas_p3_cached:
            active_key = 11415
            active_circuit = "Las Vegas"
        elif brazil_race_cached:
            active_key = 11412
            active_circuit = "Interlagos"
        elif brazil_p3_cached:
            active_key = 11407
            active_circuit = "Interlagos"
        elif cota_cached:
            active_key = 11389
            active_circuit = "Circuit of the Americas"
        else:
            active_key = 11388
            active_circuit = "Marina Bay Street Circuit"
        default_state = LiveSessionState(session_key=active_key, circuit_name=active_circuit, year=2026)
        for cache_name, loader in [
            (f"drivers_session_key-{active_key}.json", default_state.load_drivers),
            (f"stints_session_key-{active_key}.json", default_state.load_stints),
            (f"pit_session_key-{active_key}.json", default_state.load_pits),
            (f"race_control_session_key-{active_key}.json", default_state.load_race_control),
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

    # Attach optional read-side TV sync delay ring buffer (completely bypassed if disabled or delay == 0)
    if delay_buffer is not None:
        app.state.delay_buffer = delay_buffer
    else:
        if enable_delay_buffer is None:
            env_flag = os.environ.get("PITWATCH_DELAY_BUFFER", "1").strip().lower()
            use_buffer = env_flag not in ("0", "false", "no", "off")
        else:
            use_buffer = bool(enable_delay_buffer)

        if use_buffer:
            app.state.delay_buffer = LiveDelayBuffer(
                session_state=app.state.session_state,
                max_delay_seconds=max_delay_seconds,
                delay_seconds=initial_delay_seconds,
                enabled=True,
            )
        else:
            app.state.delay_buffer = None

    # Include routers
    app.include_router(session.router)
    app.include_router(telemetry.router)
    app.include_router(stream.router)
    app.include_router(weather.router)
    app.include_router(strategy.router)
    app.include_router(replay.router)
    app.include_router(calendar.router)

    return app
