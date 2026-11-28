from fastapi import APIRouter, Request
from pitwatch.api.schemas import CurrentWeatherResponse

router = APIRouter(prefix="/v1/weather", tags=["weather"])


@router.get("/current", response_model=CurrentWeatherResponse)
async def get_current_weather(request: Request):
    delay_buffer = getattr(request.app.state, "delay_buffer", None)
    if delay_buffer is not None:
        delayed = delay_buffer.get_weather()
        if delayed is not None:
            return CurrentWeatherResponse(**delayed)
    state = request.app.state.session_state
    weather_summary = state.get_current_weather()
    return CurrentWeatherResponse(**weather_summary)
