from datetime import datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, Field
from pitwatch.state.timing import FastestLapRecord


class DriverMeta(BaseModel):
    driver_number: int
    driver_code: str
    team_name: str
    team_colour: Optional[str] = None
    current_position: int
    current_lap: int = 1
    current_compound: str = "WET"
    tyre_age_laps: int = 0
    in_pit: bool = False
    pit_stops: int = 0
    last_pit_duration: Optional[float] = None
    last_pit_stop_duration: Optional[float] = None
    last_pit_lap: Optional[int] = None
    seconds_since_last_pit: Optional[float] = None
    tyre_deg_rate: Optional[float] = None
    tyre_pace_delta_5l: Optional[float] = None
    avg_pace_5l: Optional[float] = None
    tyre_deg_status: str = "WARMING"
    tyre_clean_laps_in_window: int = 0
    tyre_sc_filtered: bool = False
    last_lap_time: Optional[float] = None
    last_lap_time_formatted: Optional[str] = None
    gap_to_leader: float = 0.0
    gap_to_leader_formatted: str = "LEADER"
    interval_ahead: float = 0.0
    interval_ahead_formatted: str = "-"
    is_retired: bool = False
    status: str = "ON TRACK"
    retirement_lap: Optional[int] = None


class TrackSituationSchema(BaseModel):
    id: str
    flag: str
    timing_sector: str = "S1"
    marshal_sector: Optional[int] = None
    turn_label: str = ""
    turn_number: Optional[int] = None
    message: str = ""
    lap_number: Optional[int] = None


class TrackStatusSchema(BaseModel):
    state: str = "NORMAL"  # NORMAL, YELLOW, DOUBLE_YELLOW, VSC, SC, RED, GREEN_CLEAR
    headline: str = "TRACK CLEAR"
    situations: List[TrackSituationSchema] = Field(default_factory=list)
    cleared_summary: Optional[str] = None
    updated_at_lap: Optional[int] = None


class SessionCurrentResponse(BaseModel):
    session_key: int
    circuit_name: str
    year: int = 2024
    session_name: str = "Grand Prix"
    status: str = "active"
    current_session_time: float
    current_lap: int = 1
    total_laps: int = 52
    total_drivers: int
    fastest_lap: Optional[FastestLapRecord] = None
    track_status: Optional[TrackStatusSchema] = None
    drivers: List[DriverMeta]


class VehicleTelemetrySnapshot(BaseModel):
    driver_number: int
    driver_code: str
    team_name: str
    team_colour: Optional[str] = None
    position: int
    current_compound: str = "WET"
    speed: int = 0
    gear: int = 0
    throttle: int = 0
    brake: int = 0
    drs: int = 0
    rpm: int = 0
    x: float = 0.0
    y: float = 0.0
    progress: float = 0.0
    gap_to_leader: float = 0.0
    gap_to_leader_formatted: str = "LEADER"
    interval_ahead: float = 0.0
    interval_ahead_formatted: str = "-"
    in_pit: bool = False
    pit_stops: int = 0
    last_pit_duration: Optional[float] = None
    last_pit_stop_duration: Optional[float] = None
    last_pit_lap: Optional[int] = None
    seconds_since_last_pit: Optional[float] = None
    tyre_deg_rate: Optional[float] = None
    tyre_pace_delta_5l: Optional[float] = None
    avg_pace_5l: Optional[float] = None
    tyre_deg_status: str = "WARMING"
    tyre_clean_laps_in_window: int = 0
    tyre_sc_filtered: bool = False
    last_lap_time: Optional[float] = None
    last_lap_time_formatted: Optional[str] = None
    best_lap_time: Optional[float] = None
    best_lap_time_formatted: Optional[str] = None
    best_lap_number: Optional[int] = None
    recent_laps: List[dict] = Field(default_factory=list)
    active_lap_time: Optional[float] = None
    active_lap_time_formatted: Optional[str] = None
    tyre_age: int = 0
    sector1_time: Optional[float] = None
    sector2_time: Optional[float] = None
    sector3_time: Optional[float] = None
    active_s1: Optional[float] = None
    active_s2: Optional[float] = None
    active_s3: Optional[float] = None
    best_s1: Optional[float] = None
    best_s2: Optional[float] = None
    best_s3: Optional[float] = None
    is_retired: bool = False
    status: str = "ON TRACK"
    retirement_lap: Optional[int] = None



class LiveTelemetryResponse(BaseModel):
    session_key: int
    session_time: float
    session_name: Optional[str] = None
    session_remaining_seconds: Optional[int] = None
    session_total_seconds: Optional[int] = None
    current_lap: int = 1
    total_laps: int = 62
    circuit_name: str = "Marina Bay Street Circuit"
    timestamp: Optional[datetime] = None
    track_temperature: Optional[float] = None
    air_temperature: Optional[float] = None
    rainfall: int = 0
    track_status: Optional[TrackStatusSchema] = None
    vehicles: List[VehicleTelemetrySnapshot]


class UpcomingSessionInfo(BaseModel):
    name: str
    circuit: str
    country: str
    round: int
    session_name: str
    date_start: str
    countdown_seconds: int


class CompletedSessionInfo(BaseModel):
    id: str
    name: str
    circuit: str
    session_key: int


class ActiveUpcomingCalendarResponse(BaseModel):
    has_active_session: bool = False
    active_session: Optional[dict] = None
    next_session: Optional[UpcomingSessionInfo] = None
    latest_completed_session: Optional[CompletedSessionInfo] = None


class VehiclePositionPayload(BaseModel):
    driver_number: int
    driver_code: str
    x: float
    y: float
    progress: float
    speed: int = 0
    throttle: int = 0
    brake: int = 0
    gear: int = 0


class PositionsStreamMessage(BaseModel):
    type: Literal["positions"] = "positions"
    session_time: float
    timestamp: str
    positions: List[VehiclePositionPayload]


class StreamDelayStatusResponse(BaseModel):
    enabled: bool = True
    delay_seconds: float = 0.0
    max_delay_seconds: float = 60.0
    buffered_seconds: float = 0.0
    is_buffering: bool = False


class StreamDelayUpdateRequest(BaseModel):
    delay_seconds: float = Field(..., ge=0.0, description="Desired TV sync delay in seconds (0 = live / disabled)")


class CrossoverAlertSchema(BaseModel):
    alert_id: str
    timestamp: datetime
    session_time: float
    severity: str
    transition: str
    current_track_temp: float
    thermal_drift_rate: float
    grip_loss_projection: float
    recommended_compound: str
    message: str


class CurrentWeatherResponse(BaseModel):
    session_key: int
    session_time: float
    timestamp: Optional[datetime] = None
    track_temperature: float
    air_temperature: float
    rainfall: int
    wind_speed: float
    wind_direction: int
    wind_x: float
    wind_y: float
    humidity: float
    pressure: Optional[float] = None
    thermal_drift_rate: float
    grip_loss_projection: float
    crossover_status: str
    recommended_compound: str
    slick_ratio: Optional[float] = 0.0
    is_track_declared_wet: Optional[bool] = False
    active_alert: Optional[CrossoverAlertSchema] = None


class RaceControlMessageSchema(BaseModel):
    session_time: Optional[float] = None
    utc: Optional[str] = None
    lap: Optional[int] = None
    category: Optional[str] = None
    flag: Optional[str] = None
    scope: Optional[str] = None
    status: Optional[str] = None
    message: str = ""

    model_config = {"extra": "allow"}


class RaceControlMessagesResponse(BaseModel):
    session_key: int
    current_session_time: float
    total_messages: int
    messages: List[RaceControlMessageSchema]


from pitwatch.strategy.engine import (
    UndercutThreatLevel,
    UndercutAssessment,
    RejoinClearance,
    CompetitorThreatSnapshot,
    ThreatMatrixResponse,
)
from pitwatch.strategy.pirelli import (
    StintPlan,
    RecommendedStrategy,
    CircuitStrategyConfig,
)

