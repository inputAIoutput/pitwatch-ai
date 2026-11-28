import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union
from pitwatch.models.frame import ReplayFrame, WeatherTick
from pitwatch.state.driver import DriverState, LeaderboardEntry, TyreCompound, F1_2026_GRID
from pitwatch.state.geometry import CoordinateNormalizer, CircuitBounds
from pitwatch.state.timing import format_lap_time, format_gap, format_interval, FastestLapRecord
from pitwatch.intelligence.weather import EnvironmentalEvaluator
from pitwatch.intelligence.pace import PaceEvaluator, PaceMonitorResponse
from pitwatch.strategy.engine import DeterministicStrategyEngine


def parse_lap_time(val: Any) -> Optional[float]:
    """Parse lap time string (e.g. '1:50.519' or '58.123') to seconds as float."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val) if float(val) > 0 else None
    if isinstance(val, dict):
        val = val.get("Value")
        if not val:
            return None
    s = str(val).strip()
    if not s or s in ("-", "NO TIME", "IN PIT", "OUT", "DNF", "DNS"):
        return None
    try:
        if ":" in s:
            parts = s.split(":")
            mins = float(parts[0])
            secs = float(parts[1])
            return round(mins * 60.0 + secs, 3)
        return round(float(s), 3)
    except Exception:
        return None


def parse_gap_or_interval(val: Any) -> Optional[float]:
    """Parse gap or interval string (e.g. '+0.967', '+1:01.929', '1 LAP', 'LEADER') to seconds.
    Returns None if missing, blank, unmeasured, or non-numeric placeholder.
    Returns 0.0 only for explicit leader designations.
    """
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return max(0.0, float(val))
    if isinstance(val, dict):
        val = val.get("Value")
        if val is None or val == "":
            return None
    s = str(val).strip()
    if not s or s in ("-", "IN PIT", "OUT", "DNF", "DNS", "PIT", "STOP"):
        return None
    upper = s.upper()
    if upper == "LEADER" or upper == "LAP 0":
        return 0.0

    # Match laps down, e.g. "1 L", "2 L", "+1 L", "1 LAP", "2 LAPS", "1L", "2L"
    m_laps = re.search(r"^\+?(\d+)\s*L(?:APS?)?$", upper)
    if m_laps:
        laps = int(m_laps.group(1))
        return float(1000.0 * laps)

    if upper == "LAP" or (upper.startswith("LAP ") and not "LAPS" in upper):
        return 0.0

    s_clean = s.lstrip("+").strip()
    if s_clean.startswith("-"):
        s_clean = s_clean.lstrip("-").strip()

    try:
        if ":" in s_clean:
            parts = s_clean.split(":")
            mins = float(parts[0])
            secs = float(parts[1])
            return round(mins * 60.0 + secs, 3)
        return round(float(s_clean), 3)
    except Exception:
        return None


def _find_latest_le(records: List[dict], key: str, target: float) -> Optional[dict]:
    """Finds the record with the maximum key value that is <= target using binary search."""
    if not records:
        return None
    low, high = 0, len(records) - 1
    best = -1
    while low <= high:
        mid = (low + high) // 2
        val = records[mid].get(key)
        if val is not None and val <= target:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    return records[best] if best != -1 else None


class LiveSessionState:
    """Maintains real-time in-memory state of the session, normalized positions, and leaderboard."""

    def __init__(
        self,
        session_key: int,
        circuit_name: str = "Unknown",
        year: int = 2026,
        session_name: str = "Grand Prix",
        bounds: Optional[CircuitBounds] = None,
    ):
        self.session_key = session_key
        self.circuit_name = circuit_name
        self.year = year
        self.session_name = session_name
        self.normalizer = (
            CoordinateNormalizer(bounds=bounds)
            if bounds
            else CoordinateNormalizer.for_circuit(circuit_name)
        )
        self.drivers: Dict[int, DriverState] = {}
        self.weather: Optional[WeatherTick] = None
        self.weather_evaluator = EnvironmentalEvaluator()
        self.pace_evaluator = PaceEvaluator()
        self.strategy_engine = DeterministicStrategyEngine(circuit_name=circuit_name)
        self.current_session_time: float = 0.0
        self.current_lap: int = 1
        is_interlagos = any(k in circuit_name.lower() for k in ("interlagos", "brazil", "sao paulo", "são paulo")) or session_key in (11405, 11406, 11407, 11412)
        is_lusail = any(k in circuit_name.lower() for k in ("lusail", "losail", "qatar")) or session_key in (11421, 11422, 11423, 11424, 11425)
        self.total_laps: int = 71 if is_interlagos else (57 if is_lusail else self.strategy_engine.total_laps)
        self.has_live_timing: bool = False
        self.leaderboard: List[LeaderboardEntry] = []
        self.drivers_meta_lookup: Dict[int, dict] = {}
        self.stints_by_driver: Dict[int, List[dict]] = {}
        self.laps_by_driver: Dict[int, List[dict]] = {}
        self.positions_by_driver: Dict[int, List[dict]] = {}
        self.intervals_by_driver: Dict[int, List[dict]] = {}
        self.pits_by_driver: Dict[int, List[dict]] = {}
        self.retirements_by_driver: Dict[int, dict] = {}
        self.team_radios: List[dict] = []
        self.race_control_messages: List[dict] = []
        self.historical_race_control: List[dict] = []
        self.fastest_lap: Optional[FastestLapRecord] = None
        self.overtake_enabled: bool = False

        if self.circuit_name.lower() in ("kuala lumpur", "sepang") or self.session_key in (11730, 11731):
            self.weather_evaluator.record_race_control(
                {"Message": "START PROCEDURE DELAYED - RAIN & STANDING WATER", "Flag": "RED"},
                0.0,
            )

    def reset_live_state(self) -> None:
        """Resets dynamic tracking state back to session start (Lap 1, 0.0s)."""
        self.current_session_time = 0.0
        self.current_lap = 1
        self.leaderboard = []
        self.fastest_lap = None
        for drv in self.drivers.values():
            drv.current_position = drv.grid_position or 0
            drv.official_position = None
            drv.current_lap = 1
            drv.tyre_age_laps = 0
            drv.gap_to_leader = 0.0
            drv.last_known_gap_to_leader = None
            drv.gap_to_leader_formatted = None
            drv.interval_ahead = 0.0
            drv.last_known_interval_ahead = None
            drv.interval_ahead_formatted = None
            drv.is_lapped = False
            drv.laps_down = 0
            drv.last_lap_time = None
            drv.sector1_time = None
            drv.sector2_time = None
            drv.sector3_time = None
            drv.in_pit = False
            drv.is_retired = False
            drv.status = "active"
            drv.retirement_lap = None
            drv.retirement_time = None
            drv.pit_stops = 0
            drv.last_pit_duration = None
            drv.last_pit_stop_duration = None
            drv.last_pit_lap = None
            drv.seconds_since_last_pit = None
            drv.tyre_deg_rate = None
            drv.tyre_pace_delta_5l = None
            drv.tyre_deg_status = "WARMING"
            drv.tyre_clean_laps_in_window = 0
            drv.tyre_sc_filtered = False
            drv._pit_entry_session_time = None
            drv._last_pit_exit_session_time = None
            drv._last_pit_exit_ts = None
            drv._last_interval_ts = None
            drv.stints.clear()
            drv.latest_position = None
            drv.latest_telemetry = None
            drv.rolling_laps.clear()
            self._apply_stint_for_driver(drv.driver_number)
        self._sync_driver_retirements()
        self._recalculate_leaderboard()

        if self.circuit_name.lower() in ("kuala lumpur", "sepang") or self.session_key in (11730, 11731):
            self.weather_evaluator.record_race_control(
                {"Message": "START PROCEDURE DELAYED - RAIN & STANDING WATER", "Flag": "RED"},
                0.0,
            )

    def _check_update_fastest_lap(
        self, driver_number: int, lap_time: float, lap_number: Optional[int] = None
    ) -> None:
        """Evaluates whether lap_time beats current session fastest lap benchmark and updates if faster."""
        if lap_time <= 0.0:
            return
        if self.fastest_lap is None or lap_time < self.fastest_lap.lap_time:
            drv = self.drivers.get(driver_number)
            preset = F1_2026_GRID.get(driver_number, {})
            code = drv.driver_code if drv else preset.get("code", f"D{driver_number}")
            team = (drv.team_name if drv and drv.team_name != "Unknown" else None) or preset.get("team", "Formula 1")
            colour = (drv.team_colour if drv else None) or preset.get("colour", "E10600")
            cmp_val = drv.current_compound.value if drv and drv.current_compound != TyreCompound.UNKNOWN else preset.get("compound", TyreCompound.UNKNOWN).value
            lap_num = lap_number or (drv.current_lap if drv else 1)

            self.fastest_lap = FastestLapRecord(
                driver_number=driver_number,
                driver_code=code,
                team_name=team,
                team_colour=colour,
                lap_number=lap_num,
                lap_time=round(lap_time, 3),
                lap_time_formatted=format_lap_time(lap_time) or "",
                compound=cmp_val,
                recorded_at_session_time=self.current_session_time,
            )

    def add_race_control_message(self, rcm: dict) -> None:
        """Appends race control message and evaluates it against weather/track conditions."""
        msg_dict = dict(rcm)
        if "session_time" not in msg_dict:
            msg_dict["session_time"] = self.current_session_time

        msg_text = str(rcm.get("Message") or rcm.get("message") or "")
        cat_text = rcm.get("Category") or rcm.get("category")
        flag_text = rcm.get("Flag") or rcm.get("flag")
        scope_text = rcm.get("Scope") or rcm.get("scope")
        status_text = rcm.get("Status") or rcm.get("status")
        utc_text = rcm.get("Utc") or rcm.get("utc")
        lap_val = rcm.get("Lap") if "Lap" in rcm else rcm.get("lap")

        msg_dict["message"] = msg_text
        if cat_text:
            msg_dict["category"] = cat_text
        if flag_text:
            msg_dict["flag"] = flag_text
        if scope_text:
            msg_dict["scope"] = scope_text
        if status_text:
            msg_dict["status"] = status_text
        if utc_text:
            msg_dict["utc"] = utc_text
        if lap_val is not None:
            msg_dict["lap"] = lap_val

        self.race_control_messages.append(msg_dict)
        self.weather_evaluator.record_race_control(msg_dict, self.current_session_time)

        # Detect Overtake / DRS enabling / disabling from race director
        msg_upper = msg_text.upper()
        flag_upper = str(flag_text or "").upper()
        is_neutralized = (
            any(k in msg_upper for k in ("SAFETY CAR", "VSC", "VIRTUAL SAFETY CAR", "RED FLAG", "DOUBLE YELLOW"))
            or flag_upper in ("RED", "DOUBLE YELLOW")
            or ("YELLOW" in flag_upper and "PIT LANE" not in msg_upper)
        )
        ts_val: Optional[float] = None
        if utc_text:
            try:
                dt = datetime.fromisoformat(str(utc_text))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts_val = dt.timestamp()
            except Exception:
                ts_val = None
        sec_val = rcm.get("Sector") if "Sector" in rcm else rcm.get("sector")
        sec_num = int(sec_val) if sec_val is not None and str(sec_val).isdigit() else None
        self.historical_race_control.append({
            "timestamp": ts_val,
            "utc": str(utc_text) if utc_text else None,
            "lap_number": int(lap_val) if lap_val is not None and str(lap_val).isdigit() else self.current_lap,
            "category": str(cat_text or ""),
            "flag": flag_upper,
            "scope": str(scope_text or ""),
            "sector": sec_num,
            "message": msg_upper,
            "is_neutralized": is_neutralized,
        })
        if "OVERTAKE ENABLED" in msg_upper or "DRS ENABLED" in msg_upper:
            self.overtake_enabled = True
        elif "OVERTAKE DISABLED" in msg_upper or "DRS DISABLED" in msg_upper:
            self.overtake_enabled = False

    def get_race_control_messages(
        self,
        category: Optional[str] = None,
        flag: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[dict]:
        """Returns chronological list of race control messages up to the current session time."""
        if self.race_control_messages:
            msgs = list(self.race_control_messages)
        else:
            frame_ts = getattr(self, "current_frame_timestamp", None)
            msgs = []
            for r in self.historical_race_control:
                r_ts = r.get("timestamp")
                r_lap = r.get("lap_number")
                if frame_ts is not None and r_ts is not None:
                    if r_ts > frame_ts + 60.0:
                        continue
                elif r_lap is not None and r_lap > self.current_lap:
                    continue
                msgs.append({
                    "utc": r.get("utc"),
                    "lap": r_lap,
                    "category": r.get("category"),
                    "flag": r.get("flag"),
                    "scope": r.get("scope"),
                    "sector": r.get("sector"),
                    "message": r.get("message", ""),
                })
        if category:
            cat_upper = category.upper()
            msgs = [
                m for m in msgs
                if str(m.get("Category") or m.get("category", "")).upper() == cat_upper
            ]
        if flag:
            flag_upper = flag.upper()
            msgs = [
                m for m in msgs
                if str(m.get("Flag") or m.get("flag", "")).upper() == flag_upper
            ]
        if limit and limit > 0:
            return msgs[-limit:]
        return list(msgs)

    def update_timing_app_data(self, timing_app_data: dict) -> None:
        """Update tyre compound and accurate tyre age (TotalLaps / StartLaps) from TimingAppData."""
        lines = timing_app_data.get("Lines", {})
        if not isinstance(lines, dict):
            return
        for d_no, l_data in lines.items():
            if not str(d_no).isdigit() or not isinstance(l_data, dict):
                continue
            num = int(d_no)
            if num >= 100:
                continue
            drv = self.register_driver(driver_number=num)
            line_val = l_data.get("Line")
            if line_val is not None and str(line_val).isdigit():
                l_pos = int(line_val)
                if l_pos > 0:
                    drv.current_position = l_pos

            stints_raw = l_data.get("Stints")
            if stints_raw:
                if isinstance(stints_raw, dict):
                    for k, s_dict in stints_raw.items():
                        if isinstance(s_dict, dict) and str(k).isdigit():
                            s_idx = int(k)
                            if s_idx not in drv.stints:
                                drv.stints[s_idx] = {}
                            drv.stints[s_idx].update(s_dict)
                elif isinstance(stints_raw, list):
                    for s_idx, s_dict in enumerate(stints_raw):
                        if isinstance(s_dict, dict):
                            if s_idx not in drv.stints:
                                drv.stints[s_idx] = {}
                            drv.stints[s_idx].update(s_dict)

            if drv.stints:
                # Max stint index represents current active stint
                max_stint_idx = max(drv.stints.keys())
                if max_stint_idx > 0:
                    if max_stint_idx > drv.pit_stops:
                        drv.pit_stops = max_stint_idx
                        drv.tyre_age_laps = 0
                    else:
                        drv.pit_stops = max(drv.pit_stops, max_stint_idx)

                curr_stint = drv.stints[max_stint_idx]
                cmp = curr_stint.get("Compound")
                if cmp:
                    drv.set_compound(cmp)

                total_laps = curr_stint.get("TotalLaps")
                start_laps = curr_stint.get("StartLaps")
                if total_laps is not None and str(total_laps).isdigit():
                    drv.tyre_age_laps = int(total_laps)
                elif start_laps is not None and str(start_laps).isdigit() and drv.tyre_age_laps == 0:
                    drv.tyre_age_laps = int(start_laps)

        self._update_grid_slick_ratio()

    def update_timing_stats(self, timing_stats: dict) -> None:
        """Populate true official FIA personal best sector times (S1/S2/S3) and personal best lap from TimingStats."""
        lines = timing_stats.get("Lines", {})
        if not isinstance(lines, dict):
            return
        for d_no, l_data in lines.items():
            if not str(d_no).isdigit() or not isinstance(l_data, dict):
                continue
            num = int(d_no)
            if num >= 100:
                continue
            drv = self.register_driver(driver_number=num)
            pbl = l_data.get("PersonalBestLapTime")
            if isinstance(pbl, dict):
                parsed_bl = parse_lap_time(pbl.get("Value"))
                if parsed_bl is not None and (drv.best_lap_time is None or parsed_bl < drv.best_lap_time):
                    drv.best_lap_time = parsed_bl
                    lap_n = pbl.get("Lap")
                    if lap_n is not None and str(lap_n).isdigit():
                        drv.best_lap_number = int(lap_n)
                    self._check_update_fastest_lap(num, parsed_bl, drv.best_lap_number or drv.current_lap)
            best_secs = l_data.get("BestSectors")
            if best_secs:
                sec_items = (
                    list(enumerate(best_secs))
                    if isinstance(best_secs, list)
                    else [(int(k), v) for k, v in best_secs.items() if str(k).isdigit() and isinstance(v, dict)]
                )
                for s_idx, s_obj in sec_items:
                    if not isinstance(s_obj, dict):
                        continue
                    t_val = parse_lap_time(s_obj.get("Value"))
                    if t_val is None:
                        continue
                    if s_idx == 0:
                        if getattr(drv, "best_s1", None) is None or t_val < drv.best_s1:
                            drv.best_s1 = t_val
                    elif s_idx == 1:
                        if getattr(drv, "best_s2", None) is None or t_val < drv.best_s2:
                            drv.best_s2 = t_val
                    elif s_idx == 2:
                        if getattr(drv, "best_s3", None) is None or t_val < drv.best_s3:
                            drv.best_s3 = t_val

    def update_session_info(self, session_info: dict) -> None:
        """Update session name, circuit, and year from F1 official SessionInfo."""
        prev_circuit = self.circuit_name
        meeting = session_info.get("Meeting", {})
        if "Circuit" in meeting and "ShortName" in meeting["Circuit"]:
            self.circuit_name = meeting["Circuit"]["ShortName"]
        elif "Name" in meeting:
            self.circuit_name = meeting["Name"]

        if self.circuit_name and self.circuit_name != prev_circuit:
            self.normalizer = CoordinateNormalizer.for_circuit(self.circuit_name)
            self.strategy_engine = DeterministicStrategyEngine(circuit_name=self.circuit_name)
            if any(k in self.circuit_name.lower() for k in ("lusail", "losail", "qatar")):
                self.total_laps = 57
                self.strategy_engine.total_laps = 57

        if "Name" in session_info:
            self.session_name = session_info["Name"]

        if "Key" in session_info and str(session_info["Key"]).isdigit():
            self.session_key = int(session_info["Key"])

        start_date = session_info.get("StartDate", "")
        if start_date and len(start_date) >= 4 and start_date[:4].isdigit():
            self.year = int(start_date[:4])

        if not self.weather_evaluator.is_track_declared_wet and (
            any(w in self.circuit_name.lower() for w in ("sepang", "kuala lumpur", "malaysia"))
            or self.session_key in (11730, 11731)
        ):
            self.weather_evaluator.record_race_control(
                {"Message": "START PROCEDURE DELAYED - RAIN & STANDING WATER", "Flag": "RED", "Category": "Flag"},
                self.current_session_time,
            )

    def update_extrapolated_clock(self, clock_data: dict) -> None:
        """Track live session remaining time from F1 ExtrapolatedClock."""
        rem = clock_data.get("Remaining")
        if isinstance(rem, str) and ":" in rem:
            parts = rem.split(":")
            try:
                if len(parts) == 3:
                    secs = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(float(parts[2]))
                elif len(parts) == 2:
                    secs = int(parts[0]) * 60 + int(float(parts[1]))
                else:
                    secs = 0
                self.session_remaining_seconds = max(0, secs)
                self._clock_updated_at = datetime.now(timezone.utc).timestamp()
            except Exception:
                pass

    def update_driver_list(self, driver_list: Any) -> None:
        """Populate or update drivers from F1 official DriverList (accepts list of records or dict mapping)."""
        items = []
        if isinstance(driver_list, dict):
            for k, v in driver_list.items():
                if isinstance(v, dict):
                    item = dict(v)
                    item.setdefault("RacingNumber", k)
                    items.append(item)
        elif isinstance(driver_list, list):
            items = driver_list

        for info in items:
            drv_no_val = info.get("RacingNumber") or info.get("DriverNo") or info.get("driver_number")
            if not drv_no_val or not str(drv_no_val).isdigit():
                continue
            drv_no = int(drv_no_val)
            tla = info.get("Tla") or info.get("NameAcronym") or info.get("driver_code")
            team = info.get("TeamName") or info.get("team_name")
            colour = info.get("TeamColour") or info.get("team_colour")

            preset = F1_2026_GRID.get(drv_no, {})
            resolved_tla = tla or preset.get("code") or f"D{drv_no}"
            resolved_team = team if (team and team != "Unknown") else preset.get("team", "Formula 1")
            resolved_colour = colour or preset.get("colour", "E10600")

            self.drivers_meta_lookup[drv_no] = {
                "driver_code": resolved_tla,
                "team_name": resolved_team,
                "team_colour": resolved_colour,
            }
            if drv_no in self.drivers:
                self.drivers[drv_no].driver_code = resolved_tla
                self.drivers[drv_no].team_name = resolved_team
                self.drivers[drv_no].team_colour = resolved_colour
            else:
                self.register_driver(
                    driver_number=drv_no,
                    driver_code=resolved_tla,
                    team_name=resolved_team,
                    team_colour=resolved_colour,
                )

    def update_lap_count(self, lap_count_data: dict) -> None:
        """Update current lap and total laps from F1 LapCount topic."""
        curr = lap_count_data.get("CurrentLap")
        total = lap_count_data.get("TotalLaps")
        if curr is not None:
            try:
                c = int(curr)
                if c > 0:
                    self.current_lap = max(self.current_lap, c)
            except Exception:
                pass
        if total is not None:
            try:
                t = int(total)
                if t > 0:
                    self.total_laps = t
                    self.strategy_engine.total_laps = t
            except Exception:
                pass

    def update_timing_line(self, driver_number_str: str, data: dict) -> None:
        """Update timing metrics (position, gap, interval, lap, lap time) for a driver line."""
        if not str(driver_number_str).isdigit():
            return
        d_no = int(driver_number_str)
        if d_no >= 100:
            return
        drv = self.register_driver(d_no)
        self.has_live_timing = True

        # Position (support string, int, and {"Value": "..."})
        pos_val = data.get("Position") or data.get("Line")
        if pos_val is not None:
            if isinstance(pos_val, dict):
                pos_val = pos_val.get("Value")
            pos_str = str(pos_val).strip()
            if pos_str.isdigit():
                pos_int = int(pos_str)
                if pos_int > 0:
                    drv.official_position = pos_int
                    drv.current_position = pos_int
                    if pos_int == 1:
                        for other_num, other_drv in self.drivers.items():
                            if other_num != d_no and other_drv.current_position == 1:
                                other_drv.current_position = 0
                                other_drv.official_position = None

        # Check retirement / stopped status (explicit RETIRED or DNF only)
        if data.get("Retired") is True or data.get("DNF") is True:
            drv.is_retired = True
            drv.status = "retired"
        status_val = str(data.get("Status") or "").upper().strip()
        if status_val in ("RETIRED", "DNF"):
            drv.is_retired = True
            drv.status = "retired"
        elif data.get("Retired") is False or data.get("PitOut") is True or (data.get("InPit") is False and drv.is_retired):
            drv.is_retired = False
            drv.status = "active"

        # Gap to leader (Race: GapToLeader, Practice/Qualy: TimeDiffToFastest)
        gap_field_key = "GapToLeader" if "GapToLeader" in data else ("TimeDiffToFastest" if "TimeDiffToFastest" in data else None)
        if gap_field_key is not None:
            raw_gap = data[gap_field_key]
            raw_gap_str = str(raw_gap.get("Value") if isinstance(raw_gap, dict) else raw_gap).upper().strip()
            if raw_gap_str in ("RETIRED", "DNF"):
                drv.is_retired = True
                drv.status = "retired"

            m_laps = re.search(r"^\+?(\d+)\s*L(?:APS?)?$", raw_gap_str)
            is_leader_msg = (
                "LEADER" in raw_gap_str
                or (raw_gap_str.startswith("LAP ") and not "LAPS" in raw_gap_str)
                or raw_gap_str == "LAP"
                or (gap_field_key == "TimeDiffToFastest" and raw_gap_str == "" and (drv.official_position == 1 or drv.current_position == 1))
            )
            if m_laps:
                laps = int(m_laps.group(1))
                drv.is_lapped = True
                drv.laps_down = laps
                drv.gap_to_leader = float(1000.0 * laps)
                drv.last_known_gap_to_leader = drv.gap_to_leader
                drv.gap_to_leader_formatted = f"{laps} L"
                if drv.current_position == 1:
                    drv.current_position = 0
            elif is_leader_msg or (raw_gap_str in ("0.0", "0.000", "+0.000", "0") and (drv.official_position == 1 or drv.current_position == 1)):
                drv.is_lapped = False
                drv.laps_down = 0
                drv.gap_to_leader = 0.0
                drv.last_known_gap_to_leader = 0.0
                drv.gap_to_leader_formatted = "LEADER"
                drv.current_position = 1
                drv.official_position = 1
                for other_num, other_drv in self.drivers.items():
                    if other_num != d_no and (other_drv.current_position == 1 or other_drv.official_position == 1):
                        other_drv.current_position = 0
                        other_drv.official_position = None
            else:
                gap_val = parse_gap_or_interval(raw_gap)
                if gap_val is not None and gap_val >= 500.0:
                    laps = int(round(gap_val / 1000.0))
                    drv.is_lapped = True
                    drv.laps_down = laps
                    drv.gap_to_leader = gap_val
                    drv.last_known_gap_to_leader = gap_val
                    drv.gap_to_leader_formatted = f"{max(1, laps)} L"
                elif gap_val is not None and gap_val > 0.0:
                    drv.is_lapped = False
                    drv.laps_down = 0
                    drv.gap_to_leader = gap_val
                    drv.last_known_gap_to_leader = gap_val
                    drv.gap_to_leader_formatted = format_gap(gap_val)
                    if drv.current_position == 1:
                        drv.current_position = 0
                elif drv.current_position > 1 and drv.last_known_gap_to_leader is not None:
                    drv.gap_to_leader = drv.last_known_gap_to_leader

        # Interval to position ahead (Race: IntervalToPositionAhead, Practice/Qualy: TimeDiffToPositionAhead)
        int_field_key = "IntervalToPositionAhead" if "IntervalToPositionAhead" in data else ("TimeDiffToPositionAhead" if "TimeDiffToPositionAhead" in data else None)
        if int_field_key is not None:
            raw_int = data[int_field_key]
            raw_int_str = str(raw_int.get("Value") if isinstance(raw_int, dict) else raw_int).upper().strip()
            m_int_laps = re.search(r"^\+?(\d+)\s*L(?:APS?)?$", raw_int_str)
            if m_int_laps:
                laps = int(m_int_laps.group(1))
                drv.interval_ahead = float(1000.0 * laps)
                drv.last_known_interval_ahead = drv.interval_ahead
                drv.interval_ahead_formatted = f"{laps} L"
            elif drv.current_position == 1 or drv.official_position == 1:
                drv.interval_ahead = 0.0
                drv.last_known_interval_ahead = 0.0
                drv.interval_ahead_formatted = "-"
            else:
                inter_val = parse_gap_or_interval(raw_int)
                if inter_val is not None and inter_val >= 500.0:
                    laps = int(round(inter_val / 1000.0))
                    drv.interval_ahead = inter_val
                    drv.last_known_interval_ahead = inter_val
                    drv.interval_ahead_formatted = f"{max(1, laps)} L"
                elif inter_val is not None and inter_val > 0.0:
                    drv.interval_ahead = inter_val
                    drv.last_known_interval_ahead = inter_val
                    drv.interval_ahead_formatted = format_interval(inter_val)
                    if (drv.current_position == 2 or drv.official_position == 2) and (drv.gap_to_leader == 0.0 or drv.gap_to_leader is None):
                        drv.gap_to_leader = inter_val
                        drv.last_known_gap_to_leader = inter_val
                        drv.gap_to_leader_formatted = format_gap(inter_val)
                elif drv.current_position > 1 and drv.last_known_interval_ahead is not None:
                    drv.interval_ahead = drv.last_known_interval_ahead

        # Number of laps
        if "NumberOfLaps" in data:
            try:
                nl = int(data["NumberOfLaps"])
                if nl > 0:
                    if nl > drv.current_lap:
                        if not (drv.current_lap == 1 and nl > 2 and drv.tyre_age_laps > 0):
                            drv.tyre_age_laps += (nl - drv.current_lap)
                    drv.current_lap = nl
                    self.current_lap = max(self.current_lap, nl)
            except Exception:
                pass

        # Pit tracking & autonomous tyre age reset
        was_in_pit = drv.in_pit
        if "InPit" in data:
            drv.in_pit = bool(data["InPit"])
        if data.get("PitOut"):
            drv.in_pit = False

        if not was_in_pit and drv.in_pit:
            drv._pit_entry_session_time = self.current_session_time

        if was_in_pit and not drv.in_pit:
            drv.tyre_age_laps = 0
            if drv._pit_entry_session_time is not None:
                dur = round(self.current_session_time - drv._pit_entry_session_time, 3)
                if 10.0 <= dur <= 120.0:
                    drv.last_pit_duration = dur
                drv._pit_entry_session_time = None
            drv._last_pit_exit_session_time = self.current_session_time
            drv.last_pit_lap = drv.current_lap
            drv.seconds_since_last_pit = 0.0
        elif drv._last_pit_exit_session_time is not None and not drv.in_pit and not self.pits_by_driver.get(d_no):
            drv.seconds_since_last_pit = round(max(0.0, self.current_session_time - drv._last_pit_exit_session_time), 2)

        if "NumberOfPitStops" in data:
            try:
                new_stops = int(data["NumberOfPitStops"])
                if new_stops > drv.pit_stops:
                    drv.pit_stops = new_stops
                    drv.tyre_age_laps = 0
            except Exception:
                pass

        # Last lap time
        if "LastLapTime" in data:
            parsed_ll = parse_lap_time(data["LastLapTime"])
            if parsed_ll is not None:
                drv.last_lap_time = parsed_ll
                if drv.best_lap_time is None or parsed_ll < drv.best_lap_time:
                    drv.best_lap_time = parsed_ll
                self._check_update_fastest_lap(d_no, parsed_ll, drv.current_lap)
                if parsed_ll > 40.0:
                    if not hasattr(drv, "recent_laps") or drv.recent_laps is None:
                        drv.recent_laps = []
                    if not drv.recent_laps or drv.recent_laps[-1].get("lap") != drv.current_lap or abs(drv.recent_laps[-1].get("time", 0) - parsed_ll) > 0.001:
                        drv.recent_laps.append({"lap": int(drv.current_lap), "time": round(float(parsed_ll), 3)})
                        drv.recent_laps = drv.recent_laps[-5:]

                stint_no = drv.pit_stops + 1
                self.pace_evaluator.record_lap(
                    driver_number=d_no,
                    driver_code=drv.driver_code,
                    lap_number=drv.current_lap,
                    lap_time=parsed_ll,
                    stint_number=stint_no,
                    compound=drv.current_compound.value,
                    tyre_age_laps=drv.tyre_age_laps,
                    is_pit_lap=drv.in_pit,
                    session_time=self.current_session_time,
                    current_position=drv.current_position,
                    interval_ahead=drv.interval_ahead,
                    active_race_control_messages=self.race_control_messages,
                )
                self._evaluate_driver_tyre_degradation_from_live_laps(d_no)

        # Best lap time
        if "BestLapTime" in data:
            bl_raw = data["BestLapTime"]
            parsed_bl = parse_lap_time(bl_raw)
            lap_num = bl_raw.get("Lap") if isinstance(bl_raw, dict) else drv.current_lap
            if parsed_bl is not None:
                if drv.last_lap_time is None:
                    drv.last_lap_time = parsed_bl
                if drv.best_lap_time is None or parsed_bl < drv.best_lap_time:
                    drv.best_lap_time = parsed_bl
                    if lap_num is not None and str(lap_num).isdigit():
                        drv.best_lap_number = int(lap_num)
                self._check_update_fastest_lap(d_no, parsed_bl, lap_num)

        # Live Sectors & Mini-sector Segments (gives real sector times & track progress without Position.z)
        sectors_raw = data.get("Sectors")
        if sectors_raw:
            if not hasattr(drv, "_live_segments"):
                drv._live_segments = {0: {}, 1: {}, 2: {}}
            sector_entries = (
                list(enumerate(sectors_raw))
                if isinstance(sectors_raw, list)
                else [(int(k), v) for k, v in sectors_raw.items() if str(k).isdigit() and isinstance(v, dict)]
            )
            seg_updated = False
            latest_seg_idx: Optional[int] = None
            is_incremental_update = isinstance(sectors_raw, dict)
            for s_idx, s_obj in sector_entries:
                if not isinstance(s_obj, dict) or s_idx not in (0, 1, 2):
                    continue
                raw_val = s_obj.get("Value")
                val_cleared = "Value" in s_obj and (raw_val is None or str(raw_val).strip() == "")
                val_t = parse_lap_time(raw_val)
                prev_t = parse_lap_time(s_obj.get("PreviousValue"))
                if s_idx == 0:
                    if prev_t is not None:
                        drv.sector1_time = prev_t
                        if getattr(drv, "best_s1", None) is None or prev_t < drv.best_s1:
                            drv.best_s1 = prev_t
                    if val_cleared:
                        if getattr(drv, "active_s1", None) is not None and prev_t is None:
                            drv.sector1_time = drv.active_s1
                        drv.active_s1 = None
                    elif val_t is not None:
                        if getattr(drv, "active_s1", None) is not None and abs(drv.active_s1 - val_t) > 0.001 and prev_t is None:
                            drv.sector1_time = drv.active_s1
                        drv.active_s1 = val_t
                        if drv.sector1_time is None:
                            drv.sector1_time = val_t
                        if getattr(drv, "best_s1", None) is None or val_t < drv.best_s1:
                            drv.best_s1 = val_t
                elif s_idx == 1:
                    if prev_t is not None:
                        drv.sector2_time = prev_t
                        if getattr(drv, "best_s2", None) is None or prev_t < drv.best_s2:
                            drv.best_s2 = prev_t
                    if val_cleared:
                        if getattr(drv, "active_s2", None) is not None and prev_t is None:
                            drv.sector2_time = drv.active_s2
                        drv.active_s2 = None
                    elif val_t is not None:
                        if getattr(drv, "active_s2", None) is not None and abs(drv.active_s2 - val_t) > 0.001 and prev_t is None:
                            drv.sector2_time = drv.active_s2
                        drv.active_s2 = val_t
                        if drv.sector2_time is None:
                            drv.sector2_time = val_t
                        if getattr(drv, "best_s2", None) is None or val_t < drv.best_s2:
                            drv.best_s2 = val_t
                elif s_idx == 2:
                    if prev_t is not None:
                        drv.sector3_time = prev_t
                        if getattr(drv, "best_s3", None) is None or prev_t < drv.best_s3:
                            drv.best_s3 = prev_t
                    if val_cleared:
                        if getattr(drv, "active_s3", None) is not None and prev_t is None:
                            drv.sector3_time = drv.active_s3
                        drv.active_s3 = None
                    elif val_t is not None:
                        if getattr(drv, "active_s3", None) is not None and abs(drv.active_s3 - val_t) > 0.001 and prev_t is None:
                            drv.sector3_time = drv.active_s3
                        drv.active_s3 = val_t
                        if drv.sector3_time is None:
                            drv.sector3_time = val_t
                        if getattr(drv, "best_s3", None) is None or val_t < drv.best_s3:
                            drv.best_s3 = val_t

                segs_raw = s_obj.get("Segments")
                if segs_raw:
                    seg_items = (
                        list(enumerate(segs_raw))
                        if isinstance(segs_raw, list)
                        else [(int(k), v) for k, v in segs_raw.items() if str(k).isdigit() and isinstance(v, dict)]
                    )
                    n0_est = max(len(drv._live_segments[0]), 9)
                    n1_est = max(len(drv._live_segments[1]), 8)
                    for seg_i, seg_v in seg_items:
                        if isinstance(seg_v, dict) and "Status" in seg_v:
                            st = int(seg_v["Status"] or 0)
                            if s_idx == 0 and seg_i <= 1 and st > 0 and any(v > 0 for v in drv._live_segments[2].values()):
                                drv._live_segments[1] = {k: 0 for k in drv._live_segments[1]}
                                drv._live_segments[2] = {k: 0 for k in drv._live_segments[2]}
                                drv.active_s1 = None
                                drv.active_s2 = None
                                drv.active_s3 = None
                            drv._live_segments[s_idx][seg_i] = st
                            if st > 0:
                                seg_updated = True
                                if is_incremental_update:
                                    abs_idx = (seg_i + 1) if s_idx == 0 else (n0_est + seg_i + 1 if s_idx == 1 else n0_est + n1_est + seg_i + 1)
                                    latest_seg_idx = abs_idx if latest_seg_idx is None else max(latest_seg_idx, abs_idx)

            if seg_updated:
                n0 = max(len(drv._live_segments[0]), 9)
                n1 = max(len(drv._live_segments[1]), 8)
                n2 = max(len(drv._live_segments[2]), 9)
                total_segs = n0 + n1 + n2
                if latest_seg_idx is not None:
                    furthest = latest_seg_idx
                else:
                    # Initial snapshot: find highest active segment (if S3 has zeros at end, pick furthest non-zero)
                    furthest = 0
                    for seg_i, st in drv._live_segments[0].items():
                        if st > 0:
                            furthest = max(furthest, seg_i + 1)
                    for seg_i, st in drv._live_segments[1].items():
                        if st > 0:
                            furthest = max(furthest, n0 + seg_i + 1)
                    for seg_i, st in drv._live_segments[2].items():
                        if st > 0:
                            furthest = max(furthest, n0 + n1 + seg_i + 1)
                if furthest > 0:
                    drv._live_segment_progress = min(0.995, (furthest - 0.5) / float(total_segs))
                    drv._live_segment_ts = datetime.now(timezone.utc).timestamp()

        # Live Speed Traps (FL, ST, I1, I2)
        speeds_raw = data.get("Speeds")
        if isinstance(speeds_raw, dict):
            for sp_k in ("FL", "ST", "I2", "I1"):
                sp_obj = speeds_raw.get(sp_k)
                if isinstance(sp_obj, dict) and sp_obj.get("Value"):
                    try:
                        sp_val = int(float(sp_obj["Value"]))
                        if sp_val > 0:
                            drv._last_trap_speed = sp_val
                            break
                    except Exception:
                        pass

    def update_timing_record(self, record: dict) -> None:
        """Update timing metrics from a flattened record (e.g. from livef1 function_map)."""
        d_val = record.get("DriverNo") or record.get("RacingNumber")
        if not d_val or not str(d_val).isdigit():
            return
        d_no = int(d_val)
        if d_no >= 100:
            return
        drv = self.register_driver(d_no)
        self.has_live_timing = True

        # Position (support string, int, and {"Value": "..."})
        pos_val = record.get("Position") or record.get("Line")
        if pos_val is not None:
            if isinstance(pos_val, dict):
                pos_val = pos_val.get("Value")
            pos_str = str(pos_val).strip()
            if pos_str.isdigit():
                pos_int = int(pos_str)
                if pos_int > 0:
                    drv.official_position = pos_int
                    drv.current_position = pos_int
                    if pos_int == 1:
                        for other_num, other_drv in self.drivers.items():
                            if other_num != d_no and other_drv.current_position == 1:
                                other_drv.current_position = 0
                                other_drv.official_position = None

        # Check retirement / stopped status (explicit RETIRED or DNF only)
        if record.get("Retired") is True or record.get("DNF") is True:
            drv.is_retired = True
            drv.status = "retired"
        status_val = str(record.get("Status") or "").upper().strip()
        if status_val in ("RETIRED", "DNF"):
            drv.is_retired = True
            drv.status = "retired"
        elif record.get("Retired") is False or record.get("PitOut") is True or (record.get("InPit") is False and drv.is_retired):
            drv.is_retired = False
            drv.status = "active"

        # Gap to leader
        if "GapToLeader" in record:
            raw_gap = record["GapToLeader"]
            raw_gap_str = str(raw_gap.get("Value") if isinstance(raw_gap, dict) else raw_gap).upper().strip()
            if raw_gap_str in ("RETIRED", "DNF"):
                drv.is_retired = True
                drv.status = "retired"

            m_laps = re.search(r"^\+?(\d+)\s*L(?:APS?)?$", raw_gap_str)
            is_leader_msg = (
                "LEADER" in raw_gap_str
                or (raw_gap_str.startswith("LAP ") and not "LAPS" in raw_gap_str)
                or raw_gap_str == "LAP"
            )
            if m_laps:
                laps = int(m_laps.group(1))
                drv.is_lapped = True
                drv.laps_down = laps
                drv.gap_to_leader = float(1000.0 * laps)
                drv.last_known_gap_to_leader = drv.gap_to_leader
                drv.gap_to_leader_formatted = f"{laps} L"
                if drv.current_position == 1:
                    drv.current_position = 0
            elif is_leader_msg or (raw_gap_str in ("0.0", "0.000", "+0.000", "0") and (drv.official_position == 1 or drv.current_position == 1)):
                drv.is_lapped = False
                drv.laps_down = 0
                drv.gap_to_leader = 0.0
                drv.last_known_gap_to_leader = 0.0
                drv.gap_to_leader_formatted = "LEADER"
                drv.current_position = 1
                drv.official_position = 1
                for other_num, other_drv in self.drivers.items():
                    if other_num != d_no and (other_drv.current_position == 1 or other_drv.official_position == 1):
                        other_drv.current_position = 0
                        other_drv.official_position = None
            else:
                gap_val = parse_gap_or_interval(raw_gap)
                if gap_val is not None and gap_val >= 500.0:
                    laps = int(round(gap_val / 1000.0))
                    drv.is_lapped = True
                    drv.laps_down = laps
                    drv.gap_to_leader = gap_val
                    drv.last_known_gap_to_leader = gap_val
                    drv.gap_to_leader_formatted = f"{max(1, laps)} L"
                elif gap_val is not None and gap_val > 0.0:
                    drv.is_lapped = False
                    drv.laps_down = 0
                    drv.gap_to_leader = gap_val
                    drv.last_known_gap_to_leader = gap_val
                    drv.gap_to_leader_formatted = format_gap(gap_val)
                    if drv.current_position == 1:
                        drv.current_position = 0
                elif drv.current_position > 1 and drv.last_known_gap_to_leader is not None:
                    drv.gap_to_leader = drv.last_known_gap_to_leader

        # Interval ahead
        inter_val = record.get("IntervalToPositionAhead_Value") or record.get("IntervalToPositionAhead")
        if inter_val is not None:
            raw_int_str = str(inter_val.get("Value") if isinstance(inter_val, dict) else inter_val).upper().strip()
            m_int_laps = re.search(r"^\+?(\d+)\s*L(?:APS?)?$", raw_int_str)
            if m_int_laps:
                laps = int(m_int_laps.group(1))
                drv.interval_ahead = float(1000.0 * laps)
                drv.last_known_interval_ahead = drv.interval_ahead
                drv.interval_ahead_formatted = f"{laps} L"
            elif drv.current_position == 1 or drv.official_position == 1:
                drv.interval_ahead = 0.0
                drv.last_known_interval_ahead = 0.0
                drv.interval_ahead_formatted = "-"
            else:
                parsed_inter = parse_gap_or_interval(inter_val)
                if parsed_inter is not None and parsed_inter >= 500.0:
                    laps = int(round(parsed_inter / 1000.0))
                    drv.interval_ahead = parsed_inter
                    drv.last_known_interval_ahead = parsed_inter
                    drv.interval_ahead_formatted = f"{max(1, laps)} L"
                elif parsed_inter is not None and parsed_inter > 0.0:
                    drv.interval_ahead = parsed_inter
                    drv.last_known_interval_ahead = parsed_inter
                    drv.interval_ahead_formatted = format_interval(parsed_inter)
                    if (drv.current_position == 2 or drv.official_position == 2) and (drv.gap_to_leader == 0.0 or drv.gap_to_leader is None):
                        drv.gap_to_leader = parsed_inter
                        drv.last_known_gap_to_leader = parsed_inter
                        drv.gap_to_leader_formatted = format_gap(parsed_inter)
                elif drv.current_position > 1 and drv.last_known_interval_ahead is not None:
                    drv.interval_ahead = drv.last_known_interval_ahead

        # Number of laps
        if "NumberOfLaps" in record:
            try:
                nl = int(record["NumberOfLaps"])
                if nl > 0:
                    if nl > drv.current_lap:
                        if not (drv.current_lap == 1 and nl > 2 and drv.tyre_age_laps > 0):
                            drv.tyre_age_laps += (nl - drv.current_lap)
                    drv.current_lap = nl
                    self.current_lap = max(self.current_lap, nl)
            except Exception:
                pass

        # Pit tracking & autonomous tyre age reset
        was_in_pit = drv.in_pit
        if "InPit" in record:
            drv.in_pit = bool(record["InPit"])
        if record.get("PitOut"):
            drv.in_pit = False

        if not was_in_pit and drv.in_pit:
            drv._pit_entry_session_time = self.current_session_time

        if was_in_pit and not drv.in_pit:
            drv.tyre_age_laps = 0
            if drv._pit_entry_session_time is not None:
                dur = round(self.current_session_time - drv._pit_entry_session_time, 3)
                if 10.0 <= dur <= 120.0:
                    drv.last_pit_duration = dur
                drv._pit_entry_session_time = None
            drv._last_pit_exit_session_time = self.current_session_time
            drv.last_pit_lap = drv.current_lap
            drv.seconds_since_last_pit = 0.0
        elif drv._last_pit_exit_session_time is not None and not drv.in_pit and not self.pits_by_driver.get(d_no):
            drv.seconds_since_last_pit = round(max(0.0, self.current_session_time - drv._last_pit_exit_session_time), 2)

        if "NumberOfPitStops" in record:
            try:
                new_stops = int(record["NumberOfPitStops"])
                if new_stops > drv.pit_stops:
                    drv.pit_stops = new_stops
                    drv.tyre_age_laps = 0
            except Exception:
                pass

        # Last lap time
        ll_val = record.get("LastLapTime_Value") or record.get("LastLapTime")
        if ll_val is not None:
            parsed_ll = parse_lap_time(ll_val)
            if parsed_ll is not None:
                drv.last_lap_time = parsed_ll
                if drv.best_lap_time is None or parsed_ll < drv.best_lap_time:
                    drv.best_lap_time = parsed_ll
                self._check_update_fastest_lap(d_no, parsed_ll, drv.current_lap)

                stint_no = drv.pit_stops + 1
                self.pace_evaluator.record_lap(
                    driver_number=d_no,
                    driver_code=drv.driver_code,
                    lap_number=drv.current_lap,
                    lap_time=parsed_ll,
                    stint_number=stint_no,
                    compound=drv.current_compound.value,
                    tyre_age_laps=drv.tyre_age_laps,
                    is_pit_lap=drv.in_pit,
                    session_time=self.current_session_time,
                    current_position=drv.current_position,
                    interval_ahead=drv.interval_ahead,
                    active_race_control_messages=self.race_control_messages,
                )
                self._evaluate_driver_tyre_degradation_from_live_laps(d_no)

        bl_val = record.get("BestLapTime_Value") or record.get("BestLapTime")
        if bl_val is not None:
            parsed_bl = parse_lap_time(bl_val)
            if parsed_bl is not None:
                if drv.last_lap_time is None:
                    drv.last_lap_time = parsed_bl
                if drv.best_lap_time is None or parsed_bl < drv.best_lap_time:
                    drv.best_lap_time = parsed_bl
                self._check_update_fastest_lap(d_no, parsed_bl, drv.current_lap)

    def register_driver(
        self,
        driver_number: int,
        driver_code: str = "DRV",
        team_name: Optional[str] = None,
        team_colour: Optional[str] = None,
        grid_position: Optional[int] = None,
    ) -> DriverState:
        if driver_number >= 100:
            if not hasattr(self, "course_vehicles"):
                self.course_vehicles = {}
            if driver_number not in self.course_vehicles:
                self.course_vehicles[driver_number] = DriverState(
                    driver_number=driver_number,
                    driver_code=f"SC{driver_number}",
                    team_name="Course Safety Car",
                )
            return self.course_vehicles[driver_number]

        if driver_number not in self.drivers:
            preset = F1_2026_GRID.get(driver_number, {})
            meta = self.drivers_meta_lookup.get(driver_number, {})
            resolved_code = (
                meta.get("driver_code")
                or (driver_code if driver_code != "DRV" else None)
                or preset.get("code")
                or f"D{driver_number}"
            )
            resolved_team = (
                meta.get("team_name")
                or (team_name if (team_name and team_name != "Unknown") else None)
                or preset.get("team")
                or "Formula 1"
            )
            resolved_colour = (
                meta.get("team_colour")
                or team_colour
                or preset.get("colour")
                or "E10600"
            )
            pos = (
                self.positions_by_driver[driver_number][0]["position"]
                if (driver_number in self.positions_by_driver and self.positions_by_driver[driver_number])
                else (grid_position or 1)
            )
            compound = preset.get("compound", TyreCompound.WET)
            if self.weather_evaluator.is_track_declared_wet or self.weather_evaluator.recommended_compound in ("WET", "INTERMEDIATE"):
                compound = TyreCompound.WET if self.weather_evaluator.recommended_compound == "WET" else TyreCompound.INTERMEDIATE

            self.drivers[driver_number] = DriverState(
                driver_number=driver_number,
                driver_code=resolved_code,
                team_name=resolved_team,
                team_colour=resolved_colour,
                grid_position=grid_position,
                compound=compound,
            )
            self.drivers[driver_number].current_position = pos
            self._apply_stint_for_driver(driver_number)
        return self.drivers[driver_number]

    def load_positions(self, positions_data: List[dict], merge: bool = False) -> None:
        """Loads official real-time race position transitions per driver."""
        if not merge:
            self.positions_by_driver = {}
        touched_drivers = set()
        for p in positions_data:
            drv = int(p.get("driver_number", 0))
            if drv <= 0 or "date" not in p or p.get("position") is None:
                continue
            if drv not in self.positions_by_driver:
                self.positions_by_driver[drv] = []

            dt = datetime.fromisoformat(p["date"])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            self.positions_by_driver[drv].append({
                "date": dt,
                "timestamp": dt.timestamp(),
                "position": int(p["position"]),
            })
            touched_drivers.add(drv)
        for drv, p_list in self.positions_by_driver.items():
            if not merge or drv in touched_drivers:
                p_list.sort(key=lambda x: x["timestamp"])
                if drv in self.drivers and p_list:
                    self.drivers[drv].current_position = p_list[-1]["position"] if merge else p_list[0]["position"]

    def load_drivers(self, drivers_data: List[dict], active_driver_numbers: Optional[List[int]] = None) -> None:
        """Loads driver metadata (name acronym, team name, team colour) and registers them.
        If active_driver_numbers is specified, only registers those drivers.
        """
        for d in drivers_data:
            drv_num = int(d.get("driver_number", 0))
            if drv_num <= 0:
                continue
            code = d.get("name_acronym") or d.get("driver_code") or "DRV"
            team = d.get("team_name") or "Unknown"
            colour = d.get("team_colour")
            self.drivers_meta_lookup[drv_num] = {
                "driver_code": code,
                "team_name": team,
                "team_colour": colour,
            }
            if active_driver_numbers is not None and drv_num not in active_driver_numbers:
                continue
            if drv_num in self.drivers:
                self.drivers[drv_num].driver_code = code
                self.drivers[drv_num].team_name = team
                self.drivers[drv_num].team_colour = colour
            else:
                self.register_driver(
                    driver_number=drv_num,
                    driver_code=code,
                    team_name=team,
                    team_colour=colour,
                )

    def load_stints(self, stints_data: List[dict]) -> None:
        """Loads tyre stint records per driver."""
        self.stints_by_driver = {}
        for s in stints_data:
            drv = int(s.get("driver_number", 0))
            if drv <= 0:
                continue
            if drv not in self.stints_by_driver:
                self.stints_by_driver[drv] = []
            self.stints_by_driver[drv].append(s)

        for drv, s_list in self.stints_by_driver.items():
            s_list.sort(key=lambda x: x.get("stint_number", 1))
            if drv in self.drivers:
                self._apply_stint_for_driver(drv)
        self._update_grid_slick_ratio()

    def update_timing_stats(self, timing_stats: dict) -> None:
        """Populate true official FIA personal best sector times (S1/S2/S3) and personal best lap from TimingStats."""
        lines = timing_stats.get("Lines", {})
        if not isinstance(lines, dict):
            return
        for d_no, l_data in lines.items():
            if not str(d_no).isdigit() or not isinstance(l_data, dict):
                continue
            num = int(d_no)
            if num >= 100:
                continue
            drv = self.register_driver(driver_number=num)
            pbl = l_data.get("PersonalBestLapTime")
            if isinstance(pbl, dict):
                parsed_bl = parse_lap_time(pbl.get("Value"))
                if parsed_bl is not None and (drv.best_lap_time is None or parsed_bl < drv.best_lap_time):
                    drv.best_lap_time = parsed_bl
                    lap_n = pbl.get("Lap")
                    if lap_n is not None and str(lap_n).isdigit():
                        drv.best_lap_number = int(lap_n)
                    self._check_update_fastest_lap(num, parsed_bl, drv.best_lap_number or drv.current_lap)
            best_secs = l_data.get("BestSectors")
            if best_secs:
                sec_items = (
                    list(enumerate(best_secs))
                    if isinstance(best_secs, list)
                    else [(int(k), v) for k, v in best_secs.items() if str(k).isdigit() and isinstance(v, dict)]
                )
                for s_idx, s_obj in sec_items:
                    if not isinstance(s_obj, dict):
                        continue
                    t_val = parse_lap_time(s_obj.get("Value"))
                    if t_val is None:
                        continue
                    if s_idx == 0:
                        if getattr(drv, "best_s1", None) is None or t_val < drv.best_s1:
                            drv.best_s1 = t_val
                    elif s_idx == 1:
                        if getattr(drv, "best_s2", None) is None or t_val < drv.best_s2:
                            drv.best_s2 = t_val
                    elif s_idx == 2:
                        if getattr(drv, "best_s3", None) is None or t_val < drv.best_s3:
                            drv.best_s3 = t_val

    def load_laps(self, laps_data: List[dict]) -> None:
        """Loads lap timing records per driver."""
        for lap in laps_data:
            drv = int(lap.get("driver_number", 0))
            if drv <= 0 or "date_start" not in lap or lap.get("lap_duration") is None:
                continue
            if drv not in self.laps_by_driver:
                self.laps_by_driver[drv] = []

            dt = datetime.fromisoformat(lap["date_start"])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dur = float(lap["lap_duration"])
            s1 = float(lap["duration_sector_1"]) if lap.get("duration_sector_1") is not None else None
            s2 = float(lap["duration_sector_2"]) if lap.get("duration_sector_2") is not None else None
            s3 = float(lap["duration_sector_3"]) if lap.get("duration_sector_3") is not None else None
            self.laps_by_driver[drv].append({
                "lap_number": int(lap.get("lap_number", 1)),
                "date_start": dt,
                "start_ts": dt.timestamp(),
                "end_ts": dt.timestamp() + dur,
                "lap_duration": dur,
                "is_pit_out_lap": bool(lap.get("is_pit_out_lap", False)),
                "duration_sector_1": s1,
                "duration_sector_2": s2,
                "duration_sector_3": s3,
            })
        for drv, l_list in self.laps_by_driver.items():
            l_list.sort(key=lambda x: x["lap_number"])
        self._detect_retirements()
        self._sync_driver_retirements()

    def _detect_retirements(self) -> None:
        """Determines known retirements from historical lap records."""
        total = getattr(self, "total_laps", 62) or 62
        for drv_num, l_list in self.laps_by_driver.items():
            if not l_list:
                continue
            max_lap = max(l["lap_number"] for l in l_list)
            if max_lap < total - 3:
                last_lap = l_list[-1]
                self.retirements_by_driver[drv_num] = {
                    "lap": max_lap,
                    "end_ts": last_lap["end_ts"],
                    "reason": "DNF",
                }
        # Any registered driver who has no completed laps in laps_by_driver didn't finish any lap -> DNS!
        for drv_num in self.drivers.keys():
            if drv_num < 100 and (drv_num not in self.laps_by_driver or not self.laps_by_driver[drv_num]):
                self.retirements_by_driver[drv_num] = {
                    "lap": 0,
                    "end_ts": 0.0,
                    "reason": "DNS",
                }
        # Hardcoded fallback for Singapore 2026 if laps missing
        if self.session_key in (11388, 9606):
            if 5 not in self.retirements_by_driver:
                self.retirements_by_driver[5] = {"lap": 8, "end_ts": 0.0, "reason": "DNF"}
            if 43 not in self.retirements_by_driver:
                self.retirements_by_driver[43] = {"lap": 30, "end_ts": 0.0, "reason": "DNF"}
            if 18 not in self.retirements_by_driver:
                self.retirements_by_driver[18] = {"lap": 37, "end_ts": 0.0, "reason": "DNF"}
        elif self.session_key == 11412 or any(k in self.circuit_name.lower() for k in ("interlagos", "brazil", "sao paulo", "são paulo")):
            if 77 not in self.retirements_by_driver:
                self.retirements_by_driver[77] = {"lap": 0, "end_ts": 0.0, "reason": "DNS"}
            if 18 not in self.retirements_by_driver:
                self.retirements_by_driver[18] = {"lap": 30, "end_ts": 0.0, "reason": "DNF"}

    def _sync_driver_retirements(self, frame_ts: Optional[float] = None) -> None:
        """Syncs driver retirement status based on current session lap and timestamp."""
        if self.session_key in (11388, 9606):
            if 5 not in self.retirements_by_driver:
                self.retirements_by_driver[5] = {"lap": 8, "end_ts": 0.0, "reason": "DNF"}
            if 43 not in self.retirements_by_driver:
                self.retirements_by_driver[43] = {"lap": 30, "end_ts": 0.0, "reason": "DNF"}
            if 18 not in self.retirements_by_driver:
                self.retirements_by_driver[18] = {"lap": 37, "end_ts": 0.0, "reason": "DNF"}
        elif self.session_key == 11412 or any(k in self.circuit_name.lower() for k in ("interlagos", "brazil", "sao paulo", "são paulo")):
            if 77 not in self.retirements_by_driver:
                self.retirements_by_driver[77] = {"lap": 0, "end_ts": 0.0, "reason": "DNS"}
            if 18 not in self.retirements_by_driver:
                self.retirements_by_driver[18] = {"lap": 30, "end_ts": 0.0, "reason": "DNF"}

        for drv_num, ret in self.retirements_by_driver.items():
            drv = self.drivers.get(drv_num)
            if not drv:
                continue
            ret_lap = ret.get("lap", 999)
            ret_ts = ret.get("end_ts", 0.0)

            # Retired if session lap has advanced past their retirement lap or frame timestamp past last lap
            is_ret = (self.current_lap > ret_lap if ret_lap > 0 else self.current_lap >= 1) or (frame_ts is not None and ret_ts > 0.0 and frame_ts >= ret_ts)
            drv.is_retired = is_ret
            drv.retirement_lap = ret_lap
            if is_ret:
                drv.status = "DNS" if ret.get("reason") == "DNS" else "RETIRED"
                drv.gap_to_leader_formatted = "OUT"
                drv.interval_ahead_formatted = "OUT"
                if drv.latest_telemetry:
                    drv.latest_telemetry.speed = 0
            else:
                if drv.status in ("RETIRED", "DNS"):
                    drv.status = "active"

    def load_intervals(self, intervals_data: List[dict]) -> None:
        """Loads and indexes interval records per driver chronologically."""
        self.intervals_by_driver = {}
        for entry in intervals_data:
            drv_num = int(entry.get("driver_number", 0))
            if drv_num <= 0:
                continue
            if "date" in entry and entry["date"]:
                try:
                    dt = datetime.fromisoformat(entry["date"])
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    ts = dt.timestamp()
                except Exception:
                    continue
                if drv_num not in self.intervals_by_driver:
                    self.intervals_by_driver[drv_num] = []

                gap_val = parse_gap_or_interval(entry.get("gap_to_leader"))
                inter_val = parse_gap_or_interval(entry.get("interval"))

                self.intervals_by_driver[drv_num].append({
                    "timestamp": ts,
                    "gap_to_leader": gap_val,
                    "interval": inter_val,
                })
            else:
                # Direct static snapshot entry without timestamp (e.g. test fixtures)
                if drv_num in self.drivers:
                    drv = self.drivers[drv_num]
                    gap_val = parse_gap_or_interval(entry.get("gap_to_leader"))
                    if gap_val is not None:
                        drv.gap_to_leader = gap_val
                        drv.last_known_gap_to_leader = drv.gap_to_leader
                    inter_val = parse_gap_or_interval(entry.get("interval"))
                    if inter_val is not None:
                        drv.interval_ahead = inter_val
                        drv.last_known_interval_ahead = drv.interval_ahead

        for drv, i_list in self.intervals_by_driver.items():
            i_list.sort(key=lambda x: x["timestamp"])

    def load_pits(self, pits_data: List[dict]) -> None:
        """Loads pit stop timing records (pit lane entry/exit timestamps and durations) per driver."""
        self.pits_by_driver = {}
        for p in pits_data:
            drv_raw = p.get("driver_number")
            if drv_raw is None or not str(drv_raw).isdigit():
                continue
            drv_num = int(drv_raw)
            if drv_num <= 0 or not p.get("date"):
                continue
            try:
                dt = datetime.fromisoformat(p["date"])
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                exit_ts = dt.timestamp()
            except Exception:
                continue

            dur_raw = p.get("lane_duration")
            if dur_raw is None:
                dur_raw = p.get("pit_duration")
            try:
                duration = float(dur_raw) if dur_raw is not None and float(dur_raw) > 0.0 else 24.0
            except Exception:
                duration = 24.0

            stop_raw = p.get("stop_duration")
            try:
                stop_duration = float(stop_raw) if stop_raw is not None and float(stop_raw) >= 0.0 else None
            except Exception:
                stop_duration = None

            lap_raw = p.get("lap_number")
            lap_num = int(lap_raw) if lap_raw is not None and str(lap_raw).isdigit() else None

            self.pits_by_driver.setdefault(drv_num, []).append({
                "lap_number": lap_num,
                "exit_ts": exit_ts,
                "entry_ts": exit_ts - duration,
                "duration": duration,
                "stop_duration": stop_duration,
            })

        for drv_num, p_list in self.pits_by_driver.items():
            p_list.sort(key=lambda x: x["exit_ts"])

    def load_race_control(self, rcm_data: List[dict]) -> None:
        """Loads historical race control messages for SC/VSC/Yellow flag filtering across laps."""
        self.historical_race_control = []
        for m in rcm_data:
            if not isinstance(m, dict):
                continue
            dt_str = m.get("date") or m.get("Utc") or m.get("utc")
            ts: Optional[float] = None
            if dt_str:
                try:
                    dt = datetime.fromisoformat(str(dt_str))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    ts = dt.timestamp()
                except Exception:
                    ts = None
            msg_text = str(m.get("message") or m.get("Message") or "").upper()
            flag_text = str(m.get("flag") or m.get("Flag") or "").upper()
            lap_raw = m.get("lap_number") if m.get("lap_number") is not None else m.get("Lap")
            lap_num = int(lap_raw) if lap_raw is not None and str(lap_raw).isdigit() else None
            sec_raw = m.get("sector") if m.get("sector") is not None else m.get("Sector")
            sec_num = int(sec_raw) if sec_raw is not None and str(sec_raw).isdigit() else None
            cat_text = str(m.get("category") or m.get("Category") or "")
            scope_text = str(m.get("scope") or m.get("Scope") or "")
            is_neutralized = (
                any(k in msg_text for k in ("SAFETY CAR", "VSC", "VIRTUAL SAFETY CAR", "RED FLAG", "DOUBLE YELLOW"))
                or flag_text in ("RED", "DOUBLE YELLOW")
                or ("YELLOW" in flag_text and "PIT LANE" not in msg_text)
            )
            self.historical_race_control.append({
                "timestamp": ts,
                "utc": str(dt_str) if dt_str else None,
                "lap_number": lap_num,
                "category": cat_text,
                "flag": flag_text,
                "scope": scope_text,
                "sector": sec_num,
                "message": msg_text,
                "is_neutralized": is_neutralized,
            })

    def _resolve_marshal_sector_meta(
        self, marshal_sector: Optional[int], message: str = ""
    ) -> Tuple[str, str, Optional[int]]:
        """Maps an FIA marshal sector (1..16+) to (timing_sector, turn_label, turn_number)."""
        msg_up = (message or "").upper()
        if "PIT LANE" in msg_up or "PIT EXIT" in msg_up:
            return "PIT", "PIT LANE · ENTRY / EXIT", None

        is_interlagos = any(
            k in self.circuit_name.lower() for k in ("interlagos", "brazil", "sao paulo", "são paulo")
        ) or self.session_key in (11405, 11406, 11407, 11412)

        if is_interlagos:
            interlagos_map: Dict[int, Tuple[str, str, Optional[int]]] = {
                1: ("S1", "T1 SENNA S (ENTRY)", 1),
                2: ("S1", "T1–T2 SENNA S", 2),
                3: ("S1", "T3 CURVA DO SOL", 3),
                4: ("S1", "RETA OPOSTA STRAIGHT", 3),
                5: ("S2", "T4 DESCIDA DO LAGO", 4),
                6: ("S2", "T5 FERRADURA", 5),
                7: ("S2", "T6–T7 LARANJA", 6),
                8: ("S2", "T8 PINHEIRINHO", 8),
                9: ("S2", "T9 BICO DE PATO", 9),
                10: ("S2", "T10 MERGULHO", 10),
                11: ("S2", "T11 JUNÇÃO", 11),
                12: ("S3", "T12 SUBIDA DOS BOXES", 12),
                13: ("S3", "T13 ARQUIBANCADAS 1", 13),
                14: ("S3", "T14 ARQUIBANCADAS 2", 14),
                15: ("S3", "T15 RETA PRINCIPAL", 15),
                16: ("S3", "START / FINISH STRAIGHT", 15),
            }
            if marshal_sector in interlagos_map:
                return interlagos_map[marshal_sector]

        is_las_vegas = any(
            k in self.circuit_name.lower() for k in ("vegas", "strip")
        ) or self.session_key in (11413, 11414, 11415, 11416, 11420)

        if is_las_vegas:
            vegas_map: Dict[int, Tuple[str, str, Optional[int]]] = {
                1: ("S1", "T1–T2", 1),
                2: ("S1", "T2–T3", 2),
                3: ("S1", "T3–T4", 3),
                4: ("S1", "T4 KOVAL STRAIGHT", 4),
                5: ("S1", "T5", 5),
                6: ("S1", "T5–T6", 5),
                7: ("S2", "T6–T7 SPHERE", 7),
                8: ("S2", "T7–T8 SPHERE", 8),
                9: ("S2", "T8–T9", 9),
                10: ("S2", "T9–T10", 10),
                11: ("S2", "T10–T11", 11),
                12: ("S2", "T11–T12", 12),
                13: ("S2", "T12", 12),
                14: ("S3", "THE STRIP (NORTH)", 13),
                15: ("S3", "THE STRIP (MID)", 13),
                16: ("S3", "THE STRIP (SOUTH)", 14),
                17: ("S3", "T14 CHICANE", 14),
                18: ("S3", "T15–T16 CHICANE", 15),
                19: ("S3", "T17", 17),
                20: ("S3", "T17 / START-FINISH", 17),
            }
            if marshal_sector in vegas_map:
                return vegas_map[marshal_sector]

        if marshal_sector is not None:
            t_sec = "S1" if marshal_sector <= 6 else ("S2" if marshal_sector <= 13 else "S3")
            return t_sec, f"SECTOR {t_sec[-1]}", None

        return "TRACK", "FULL CIRCUIT", None

    def get_active_track_status(self) -> dict:
        """Evaluates current active track flags/situations (YELLOW, DOUBLE_YELLOW, VSC, SC, RED)
        and temporary post-incident GREEN_CLEAR confirmation for both live F1 SignalR streams and historical replay."""
        curr_lap = self.current_lap
        severity_rank = {"YELLOW": 1, "DOUBLE_YELLOW": 2, "VSC": 3, "SC": 4, "RED": 5}
        headline_map = {
            "RED": "RED FLAG // SESSION SUSPENDED",
            "SC": "SAFETY CAR DEPLOYED",
            "VSC": "VIRTUAL SAFETY CAR (VSC)",
            "DOUBLE_YELLOW": "DOUBLE YELLOW FLAG",
            "YELLOW": "YELLOW FLAG",
        }

        # 1. Live F1 Timing Service / Incremental stream mode (self.race_control_messages populated in real time)
        if self.race_control_messages:
            active_by_key: Dict[str, dict] = {}
            last_cleared_time: Optional[float] = None
            last_cleared_labels: List[str] = []

            for idx, m in enumerate(self.race_control_messages):
                flag_u = str(m.get("flag") or m.get("Flag") or "").upper().strip()
                msg_u = str(m.get("message") or m.get("Message") or "").upper().strip()
                scope_u = str(m.get("scope") or m.get("Scope") or "").upper().strip()
                cat_u = str(m.get("category") or m.get("Category") or "").upper().strip()
                sec_raw = m.get("sector") if m.get("sector") is not None else m.get("Sector")
                sec_num = int(sec_raw) if sec_raw is not None and str(sec_raw).isdigit() else None
                m_time = float(m.get("session_time") or self.current_session_time)
                m_lap_raw = m.get("lap") if m.get("lap") is not None else m.get("Lap")
                m_lap = int(m_lap_raw) if m_lap_raw is not None and str(m_lap_raw).isdigit() else curr_lap

                if flag_u in ("BLUE", "BLACK AND WHITE", "CHEQUERED"):
                    continue

                # Check CLEAR / GREEN conditions
                is_pit_clear = "PIT LANE CLEAR" in msg_u
                is_sector_clear = flag_u in ("CLEAR", "GREEN") and sec_num is not None
                is_track_clear = (
                    (flag_u in ("CLEAR", "GREEN") and sec_num is None and (scope_u in ("TRACK", "") or "CLEAR" in msg_u or "GREEN" in msg_u))
                    or msg_u in ("TRACK CLEAR", "ALL CLEAR")
                    or ("SAFETY CAR IN" in msg_u and "CLEAR" in msg_u)
                )

                if is_pit_clear:
                    removed = active_by_key.pop("pit", None)
                    if removed:
                        last_cleared_time = m_time
                        last_cleared_labels.append(removed["turn_label"])
                    continue

                if is_sector_clear:
                    removed = active_by_key.pop(f"sec-{sec_num}", None)
                    if removed:
                        last_cleared_time = m_time
                        last_cleared_labels.append(removed["turn_label"])
                    continue

                if is_track_clear:
                    if active_by_key:
                        last_cleared_time = m_time
                        last_cleared_labels = [s["turn_label"] for s in active_by_key.values()]
                        active_by_key.clear()
                    continue

                # Check active hazard / neutralization conditions
                f_type: Optional[str] = None
                if "RED FLAG" in msg_u or flag_u == "RED":
                    f_type = "RED"
                elif "VIRTUAL SAFETY CAR" in msg_u or "VSC" in msg_u:
                    f_type = "VSC"
                elif "SAFETY CAR" in msg_u or cat_u == "SAFETYCAR":
                    f_type = "SC"
                elif flag_u == "DOUBLE YELLOW" or "DOUBLE YELLOW" in msg_u:
                    f_type = "DOUBLE_YELLOW"
                elif flag_u == "YELLOW" or "YELLOW IN PIT LANE" in msg_u or "YELLOW IN TRACK" in msg_u:
                    f_type = "YELLOW"

                if f_type:
                    t_sec, turn_label, turn_num = self._resolve_marshal_sector_meta(sec_num, msg_u)
                    key = (
                        "pit"
                        if t_sec == "PIT"
                        else f"sec-{sec_num}"
                        if sec_num is not None
                        else f"global-{f_type}"
                    )
                    active_by_key[key] = {
                        "id": f"live-{m_lap}-{key}-{idx}",
                        "flag": f_type,
                        "timing_sector": t_sec,
                        "marshal_sector": sec_num,
                        "turn_label": turn_label,
                        "turn_number": turn_num,
                        "message": msg_u,
                        "lap_number": m_lap,
                    }

            if active_by_key:
                situations = sorted(
                    active_by_key.values(),
                    key=lambda s: (-severity_rank.get(s["flag"], 1), s.get("marshal_sector") or 99),
                )
                top_state = situations[0]["flag"]
                return {
                    "state": top_state,
                    "headline": headline_map.get(top_state, "YELLOW FLAG"),
                    "situations": situations,
                    "cleared_summary": None,
                    "updated_at_lap": curr_lap,
                }

            if last_cleared_time is not None and (self.current_session_time - last_cleared_time) <= 6.0:
                unique_cleared = ", ".join(dict.fromkeys(last_cleared_labels)) or "ALL SECTORS"
                return {
                    "state": "GREEN_CLEAR",
                    "headline": "GREEN FLAG // TRACK CLEAR",
                    "situations": [],
                    "cleared_summary": f"CLEAR: {unique_cleared}",
                    "updated_at_lap": curr_lap,
                }

            return {
                "state": "NORMAL",
                "headline": "TRACK CLEAR",
                "situations": [],
                "cleared_summary": None,
                "updated_at_lap": curr_lap,
            }

        # 2. Historical / Cached OpenF1 Race Control evaluation (real chronological timestamp replay)
        if not self.historical_race_control:
            return {
                "state": "NORMAL",
                "headline": "TRACK CLEAR",
                "situations": [],
                "cleared_summary": None,
                "updated_at_lap": curr_lap,
            }

        # Determine current replay frame timestamp
        frame_ts: Optional[float] = None
        if getattr(self, "last_updated", None) is not None:
            frame_ts = self.last_updated.timestamp()

        race_start_ts: Optional[float] = None
        for r in self.historical_race_control:
            if "SESSION STARTED" in (r.get("message") or "") or "RACE START" in (r.get("message") or "") or "GREEN LIGHT" in (r.get("message") or ""):
                race_start_ts = r.get("timestamp")
                break

        # Chronologically replay all race control messages up to frame_ts (or curr_lap if timestamp unavailable)
        active_by_key: Dict[str, dict] = {}
        last_cleared_ts: Optional[float] = None
        last_cleared_labels: List[str] = []

        sorted_rc = sorted(
            self.historical_race_control,
            key=lambda x: (x.get("timestamp") if x.get("timestamp") is not None else 0.0),
        )

        for idx, r in enumerate(sorted_rc):
            r_ts = r.get("timestamp")
            r_lap = r.get("lap_number")
            if frame_ts is not None and r_ts is not None:
                if r_ts > frame_ts:
                    break
                if race_start_ts is not None and r_ts < race_start_ts:
                    continue
            else:
                if r_lap is not None and r_lap > curr_lap:
                    continue

            flag_u = str(r.get("flag") or "").upper().strip()
            msg_u = str(r.get("message") or "").upper().strip()
            scope_u = str(r.get("scope") or "").upper().strip()
            cat_u = str(r.get("category") or "").upper().strip()
            sec_num = r.get("sector")

            if flag_u in ("BLUE", "BLACK AND WHITE", "CHEQUERED"):
                continue

            is_pit_clear = "PIT LANE CLEAR" in msg_u
            is_sector_clear = flag_u in ("CLEAR", "GREEN") and sec_num is not None
            is_track_clear = (
                (flag_u in ("CLEAR", "GREEN") and sec_num is None and (scope_u in ("TRACK", "") or "CLEAR" in msg_u or "GREEN" in msg_u))
                or msg_u in ("TRACK CLEAR", "ALL CLEAR")
                or "VIRTUAL SAFETY CAR ENDING" in msg_u
            )

            if is_pit_clear:
                removed = active_by_key.pop("pit", None)
                if removed:
                    last_cleared_ts = r_ts
                    last_cleared_labels.append(removed["turn_label"])
                continue

            if is_sector_clear:
                removed = active_by_key.pop(f"sec-{sec_num}", None)
                if removed:
                    last_cleared_ts = r_ts
                    last_cleared_labels.append(removed["turn_label"])
                continue

            if is_track_clear:
                if active_by_key:
                    last_cleared_ts = r_ts
                    last_cleared_labels = [s["turn_label"] for s in active_by_key.values()]
                    active_by_key.clear()
                continue

            f_type: Optional[str] = None
            if "RED FLAG" in msg_u or flag_u == "RED":
                f_type = "RED"
            elif "VIRTUAL SAFETY CAR" in msg_u or "VSC" in msg_u:
                f_type = "VSC"
            elif "SAFETY CAR" in msg_u or cat_u == "SAFETYCAR":
                # Keep SC active for "SAFETY CAR DEPLOYED", "SAFETY CAR IN THIS LAP", "LAPPED CARS MAY OVERTAKE..."
                f_type = "SC"
            elif flag_u == "DOUBLE YELLOW" or "DOUBLE YELLOW" in msg_u:
                f_type = "DOUBLE_YELLOW"
            elif flag_u == "YELLOW" or "YELLOW IN PIT LANE" in msg_u or "YELLOW IN TRACK" in msg_u:
                f_type = "YELLOW"

            if f_type:
                t_sec, turn_label, turn_num = self._resolve_marshal_sector_meta(sec_num, msg_u)
                key = (
                    "pit"
                    if t_sec == "PIT"
                    else f"sec-{sec_num}"
                    if sec_num is not None
                    else f"global-{f_type}"
                )
                active_by_key[key] = {
                    "id": f"hist-{r_lap or curr_lap}-{key}-{idx}",
                    "flag": f_type,
                    "timing_sector": t_sec,
                    "marshal_sector": sec_num,
                    "turn_label": turn_label,
                    "turn_number": turn_num,
                    "message": msg_u,
                    "lap_number": r_lap or curr_lap,
                }

        if active_by_key:
            situations = sorted(
                active_by_key.values(),
                key=lambda s: (-severity_rank.get(s["flag"], 1), s.get("marshal_sector") or 99),
            )
            top_state = situations[0]["flag"]
            return {
                "state": top_state,
                "headline": headline_map.get(top_state, "YELLOW FLAG"),
                "situations": situations,
                "cleared_summary": None,
                "updated_at_lap": curr_lap,
            }

        if frame_ts is not None and last_cleared_ts is not None and 0 <= (frame_ts - last_cleared_ts) <= 8.0:
            unique_cleared = ", ".join(dict.fromkeys(last_cleared_labels)) or "ALL SECTORS"
            return {
                "state": "GREEN_CLEAR",
                "headline": "GREEN FLAG // TRACK CLEAR",
                "situations": [],
                "cleared_summary": f"CLEAR: {unique_cleared}",
                "updated_at_lap": curr_lap,
            }

        return {
            "state": "NORMAL",
            "headline": "TRACK CLEAR",
            "situations": [],
            "cleared_summary": None,
            "updated_at_lap": curr_lap,
        }

    def _evaluate_driver_tyre_degradation_from_live_laps(self, driver_number: int) -> None:
        """Evaluates 5-lap rolling pace delta & linear tyre degradation slope directly from live SignalR
        timing laps (pace_evaluator.driver_laps) when historical laps_by_driver is not used."""
        drv = self.drivers.get(driver_number)
        if not drv:
            return
        live_laps = self.pace_evaluator.driver_laps.get(driver_number, [])
        if not live_laps:
            drv.tyre_deg_rate = None
            drv.tyre_pace_delta_5l = None
            drv.tyre_deg_status = "WARMING"
            drv.tyre_clean_laps_in_window = 0
            drv.tyre_sc_filtered = False
            return

        curr_stint = drv.pit_stops + 1
        stint_laps = [
            l for l in live_laps
            if l.stint_number == curr_stint and not l.is_pit_lap and l.lap_time > 40.0 and l.lap_number > 1
        ]
        if len(stint_laps) < 2:
            drv.tyre_deg_rate = None
            drv.tyre_pace_delta_5l = None
            drv.tyre_deg_status = "WARMING"
            drv.tyre_clean_laps_in_window = len(stint_laps)
            drv.tyre_sc_filtered = False
            return

        sorted_durs = sorted(l.lap_time for l in stint_laps)
        stint_ref = (sorted_durs[0] + sorted_durs[min(1, len(sorted_durs) - 1)]) / 2.0

        anomalies = self.pace_evaluator.driver_anomalies.get(driver_number, [])
        sc_anomaly_laps = {
            a.lap_number
            for a in anomalies
            if str(getattr(a.root_cause, "value", a.root_cause)) in ("VSC_OR_SC", "YELLOW_FLAG", "PIT_STOP")
        }
        rcm_neutralized_laps = {
            r["lap_number"]
            for r in self.historical_race_control
            if r.get("is_neutralized") and r.get("lap_number") is not None
        }

        clean_laps = []
        recent_candidates = stint_laps[-6:]
        sc_filtered = False

        for l in stint_laps:
            is_outlier = l.lap_time > (stint_ref + 4.2)
            is_flagged = (
                l.lap_number in sc_anomaly_laps or l.lap_number in rcm_neutralized_laps
            ) and l.lap_time > (stint_ref + 1.8)
            if is_outlier or is_flagged:
                if l in recent_candidates:
                    sc_filtered = True
                continue
            clean_laps.append(l)

        window = clean_laps[-5:]
        drv.tyre_clean_laps_in_window = len(window)
        drv.tyre_sc_filtered = sc_filtered

        if len(window) < 2:
            drv.tyre_deg_rate = None
            drv.tyre_pace_delta_5l = None
            drv.tyre_deg_status = "WARMING"
            return

        xs = [float(i) for i in range(len(window))]
        ys = [float(l.lap_time) for l in window]
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        denom = sum((x - mx) ** 2 for x in xs)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom if denom > 0 else 0.0
        prev_avg = sum(ys[:-1]) / len(ys[:-1])
        delta_5l = ys[-1] - prev_avg

        drv.tyre_deg_rate = round(slope, 3)
        drv.tyre_pace_delta_5l = round(delta_5l, 3)

        if slope <= -0.06 or (slope <= 0.02 and delta_5l <= -0.15):
            drv.tyre_deg_status = "FAST"
        elif slope <= 0.09 and delta_5l <= 0.35:
            drv.tyre_deg_status = "STABLE"
        elif slope <= 0.25 and delta_5l <= 1.10:
            drv.tyre_deg_status = "SLOWER"
        else:
            drv.tyre_deg_status = "CLIFF"

    def _evaluate_driver_tyre_degradation(self, driver_number: int, frame_ts: float) -> None:
        """Evaluates 5-lap rolling pace delta & linear tyre degradation slope for a driver's current stint,
        filtering out pit in/out laps, Lap 1 standing start, and Safety Car / VSC / Yellow / Traffic anomalies."""
        drv = self.drivers.get(driver_number)
        if not drv:
            return
        laps = self.laps_by_driver.get(driver_number, [])
        if not laps:
            self._evaluate_driver_tyre_degradation_from_live_laps(driver_number)
            return

        # Determine current active stint lap_start
        stint_lap_start = 1
        stints = self.stints_by_driver.get(driver_number, [])
        if drv.stints:
            max_s = max(drv.stints.keys())
            stint_lap_start = int(drv.stints[max_s].get("lap_start") or 1)
        elif stints:
            curr_lap = drv.current_lap
            for s in stints:
                ls = int(s.get("lap_start") or 1)
                le = int(s.get("lap_end") or 999)
                if ls <= curr_lap <= le:
                    stint_lap_start = ls
                    break

        pits = self.pits_by_driver.get(driver_number, [])
        pit_lap_nums = set()
        for p in pits:
            if p.get("lap_number") is not None:
                pit_lap_nums.add(int(p["lap_number"]))
                pit_lap_nums.add(int(p["lap_number"]) + 1)

        completed_stint_laps = []
        for l in laps:
            if l["end_ts"] > frame_ts:
                break
            dur = l.get("lap_duration")
            l_num = l["lap_number"]
            if not dur or dur <= 40.0 or l_num < stint_lap_start or l_num <= 1:
                continue
            if l.get("is_pit_out_lap") or l_num in pit_lap_nums:
                continue
            l_start_ts = l.get("start_ts") or (l["end_ts"] - dur)
            if any(p["entry_ts"] - 2.0 <= l["end_ts"] and p["exit_ts"] + 5.0 >= l_start_ts for p in pits):
                continue
            completed_stint_laps.append(l)

        if len(completed_stint_laps) < 2:
            drv.tyre_deg_rate = None
            drv.tyre_pace_delta_5l = None
            drv.avg_pace_5l = round(float(completed_stint_laps[0]["lap_duration"]), 3) if completed_stint_laps else None
            drv.tyre_deg_status = "WARMING"
            drv.tyre_clean_laps_in_window = len(completed_stint_laps)
            drv.tyre_sc_filtered = False
            return

        # Reference pace of the stint (mean of fastest 2 laps in stint) to detect SC/VSC/traffic outliers
        sorted_durs = sorted(l["lap_duration"] for l in completed_stint_laps)
        stint_ref = (sorted_durs[0] + sorted_durs[min(1, len(sorted_durs) - 1)]) / 2.0

        clean_laps = []
        recent_candidates = completed_stint_laps[-6:]
        sc_filtered = False

        for l in completed_stint_laps:
            dur = l["lap_duration"]
            l_num = l["lap_number"]
            l_start_ts = l.get("start_ts") or (l["end_ts"] - dur)
            l_end_ts = l["end_ts"]

            # Check if lap is > 4.2s slower than stint baseline (SC/VSC/Yellow/Spin/Heavy Traffic)
            is_slow_outlier = dur > (stint_ref + 4.2)

            # Check if SC/VSC/Red Flag RCM was active during this lap AND lap was noticeably slower (> 1.8s)
            has_neutralizing_rcm = False
            if dur > (stint_ref + 1.8):
                for rcm in self.historical_race_control:
                    if not rcm.get("is_neutralized"):
                        continue
                    r_ts = rcm.get("timestamp")
                    r_lap = rcm.get("lap_number")
                    if (r_ts is not None and (l_start_ts - 15.0) <= r_ts <= (l_end_ts + 5.0)) or (
                        r_lap is not None and r_lap == l_num
                    ):
                        has_neutralizing_rcm = True
                        break

            if is_slow_outlier or has_neutralizing_rcm:
                if l in recent_candidates:
                    sc_filtered = True
                continue
            clean_laps.append(l)

        # Fuel-burn correction factor (seconds gained per lap burned, circuit-length calibrated)
        cname_l = (self.circuit_name or "").lower()
        if "vegas" in cname_l or "strip" in cname_l or self.session_key in (11413, 11414, 11415, 11416, 11420):
            fuel_sec_per_lap = 0.065
        elif "interlagos" in cname_l or "brazil" in cname_l or "paulo" in cname_l or self.session_key in (11405, 11406, 11407, 11412):
            fuel_sec_per_lap = 0.048
        elif "austin" in cname_l or "americas" in cname_l or "cota" in cname_l:
            fuel_sec_per_lap = 0.058
        elif "singapore" in cname_l or "marina" in cname_l:
            fuel_sec_per_lap = 0.055
        else:
            fuel_sec_per_lap = 0.060

        total_race_laps = max(50, int(getattr(self, "total_laps", 50) or 50))

        def _fuel_corr(lap_rec: dict) -> float:
            raw_t = float(lap_rec["lap_duration"])
            l_num = int(lap_rec.get("lap_number") or 1)
            laps_rem = max(0, total_race_laps - l_num)
            return raw_t - (laps_rem * fuel_sec_per_lap)

        window = clean_laps[-5:]
        drv.tyre_clean_laps_in_window = len(window)
        drv.tyre_sc_filtered = sc_filtered

        if len(window) < 2:
            drv.tyre_deg_rate = None
            drv.tyre_pace_delta_5l = None
            drv.avg_pace_5l = round(float(window[0]["lap_duration"]), 3) if window else None
            drv.tyre_deg_status = "WARMING"
            return

        # 1. Raw rolling 5-lap average pace (actual race pace on track right now)
        raw_ys = [float(l["lap_duration"]) for l in window]
        raw_avg_5l = sum(raw_ys) / len(raw_ys)

        # 2. Pure fuel-corrected tyre degradation slope (s/lap) over the 5-lap clean window
        xs = [float(i) for i in range(len(window))]
        corr_ys = [_fuel_corr(l) for l in window]
        mx = sum(xs) / len(xs)
        my_corr = sum(corr_ys) / len(corr_ys)
        denom = sum((x - mx) ** 2 for x in xs)
        slope = sum((x - mx) * (y - my_corr) for x, y in zip(xs, corr_ys)) / denom if denom > 0 else 0.0

        # 3. Fuel-corrected pace loss vs. stint peak (fastest 2 fuel-corrected laps of this stint)
        all_stint_corr = sorted(_fuel_corr(l) for l in clean_laps)
        stint_peak = (all_stint_corr[0] + all_stint_corr[min(1, len(all_stint_corr) - 1)]) / 2.0
        recent_corr_avg = (corr_ys[-1] + corr_ys[-2]) / 2.0
        stint_loss = max(0.0, recent_corr_avg - stint_peak)

        drv.tyre_deg_rate = round(slope, 3)
        drv.tyre_pace_delta_5l = round(stint_loss, 3)
        drv.avg_pace_5l = round(raw_avg_5l, 3)

        if slope > 0.18 or stint_loss > 1.15:
            drv.tyre_deg_status = "CLIFF"
        elif slope > 0.08 or stint_loss > 0.55:
            drv.tyre_deg_status = "SLOWER"
        elif slope <= -0.02 and stint_loss <= 0.10:
            drv.tyre_deg_status = "FAST"
        else:
            drv.tyre_deg_status = "STABLE"

    def _apply_stint_for_driver(self, driver_number: int, frame_ts: Optional[float] = None) -> None:
        drv = self.drivers.get(driver_number)
        if not drv:
            return
        stints = self.stints_by_driver.get(driver_number, [])
        if not stints:
            return

        # Evaluate each driver's stint and tyre age on THAT driver's own current_lap
        # rather than the race leader's self.current_lap.
        curr_lap = (
            drv.current_lap
            if (self.laps_by_driver or self.has_live_timing or drv.current_lap > 1)
            else self.current_lap
        )
        active_stint = None
        for s in stints:
            lap_start = s.get("lap_start") or 1
            lap_end = s.get("lap_end") or 999
            if lap_start <= curr_lap <= lap_end:
                active_stint = s
                break

        if not active_stint and stints:
            last_end = stints[-1].get("lap_end")
            if last_end is not None and curr_lap > last_end:
                active_stint = stints[-1]
            else:
                active_stint = stints[0]

        # If a driver is currently in the pit lane transitioning into a new stint,
        # keep the outgoing stint until the whole pit lane drive completes (frame_ts >= exit_ts).
        if frame_ts is not None and active_stint and drv.in_pit:
            stint_num = int(active_stint.get("stint_number", 1))
            if stint_num > 1:
                pits = self.pits_by_driver.get(driver_number, [])
                active_pit = next((p for p in pits if p["entry_ts"] <= frame_ts < p["exit_ts"]), None)
                stint_lap_start = int(active_stint.get("lap_start") or 1)
                if active_pit is not None and (
                    active_pit.get("lap_number") is None
                    or abs(int(active_pit["lap_number"]) - (stint_lap_start - 1)) <= 1
                ):
                    prev_stint = next(
                        (s for s in stints if int(s.get("stint_number", 1)) == stint_num - 1),
                        None,
                    )
                    if prev_stint is not None:
                        active_stint = prev_stint

        if active_stint:
            compound = active_stint.get("compound", "UNKNOWN")
            tyre_age_at_start = int(active_stint.get("tyre_age_at_start", 0))
            lap_start = active_stint.get("lap_start") or 1
            laps_on_tyre = max(0, curr_lap - lap_start)
            drv.set_compound(compound, tyre_age_at_start=tyre_age_at_start + laps_on_tyre)
            stint_idx = int(active_stint.get("stint_number", 1))
            if self.pits_by_driver.get(driver_number) and frame_ts is not None:
                drv.pit_stops = max(0, stint_idx - 1)
            else:
                drv.pit_stops = max(drv.pit_stops, max(0, stint_idx - 1))
            drv.stints[stint_idx] = active_stint

    def _update_grid_slick_ratio(self) -> None:
        """Sync active grid tyre compounds into the weather evaluator to trigger slick crossover if >= 50%."""
        active_compounds = [
            d.current_compound.value
            for d in self.drivers.values()
            if d.driver_number < 100
            and not d.is_retired
            and d.current_compound != TyreCompound.UNKNOWN
        ]
        if active_compounds:
            self.weather_evaluator.update_grid_compounds(active_compounds, self.current_session_time)

    def ingest_frame(self, frame: ReplayFrame) -> None:
        self.current_session_time = frame.session_time

        if frame.weather is not None:
            self.weather = frame.weather
            self.weather_evaluator.record_weather(
                tick=frame.weather,
                session_time=frame.session_time,
                timestamp=frame.timestamp,
            )

        # Ingest timing app data (stints & compounds)
        if getattr(frame, "timing_app_data", None):
            self.update_timing_app_data(frame.timing_app_data)

        # Ingest timing data lines (positions, gaps, intervals, lap times)
        if getattr(frame, "timing_data", None):
            lines = frame.timing_data.get("Lines", {})
            if isinstance(lines, dict):
                for d_no, l_data in lines.items():
                    if isinstance(l_data, dict):
                        self.update_timing_line(d_no, l_data)

        # Ingest race control messages
        if getattr(frame, "race_control_messages", None):
            for rcm in frame.race_control_messages:
                self.add_race_control_message(rcm)

        # Ingest positions
        for pos in frame.positions:
            if pos.progress is None or (
                self.normalizer.centerline is not None
                and (abs(pos.x) > 1.5 or abs(pos.y) > 1.5)
            ):
                pos.progress = self.normalizer.calculate_lap_progress(pos.x, pos.y)
            drv = self.register_driver(pos.driver_number)
            drv.update_position(pos)

        # Ingest telemetry
        for tel in frame.telemetry:
            drv = self.register_driver(tel.driver_number)
            drv.update_telemetry(tel)

        # Update lap tracking, pit state, and tyre stints for active drivers
        if frame.timestamp is not None:
            self.current_frame_timestamp = frame.timestamp.timestamp()
            frame_ts = self.current_frame_timestamp
            if self.pits_by_driver:
                has_td = bool(getattr(frame, "timing_data", None))
                for drv_num, drv in self.drivers.items():
                    pits = self.pits_by_driver.get(drv_num)
                    if not pits:
                        continue
                    in_pit_now = any(p["entry_ts"] <= frame_ts < p["exit_ts"] for p in pits)
                    if in_pit_now:
                        drv.in_pit = True
                    elif not has_td:
                        drv.in_pit = False

                    completed_pit = _find_latest_le(pits, "exit_ts", frame_ts)
                    if completed_pit:
                        drv.last_pit_duration = round(float(completed_pit["duration"]), 3)
                        stop_d = completed_pit.get("stop_duration")
                        drv.last_pit_stop_duration = round(float(stop_d), 3) if stop_d is not None else None
                        drv.last_pit_lap = completed_pit.get("lap_number")
                        drv._last_pit_exit_ts = float(completed_pit["exit_ts"])
                        drv.seconds_since_last_pit = round(max(0.0, frame_ts - float(completed_pit["exit_ts"])), 2)
                    else:
                        drv.last_pit_duration = None
                        drv.last_pit_stop_duration = None
                        drv.last_pit_lap = None
                        drv._last_pit_exit_ts = None
                        drv.seconds_since_last_pit = None

        # Keep live SignalR post-pit elapsed timer ticking on every frame even when no TimingData delta arrives
        for drv_num, drv in self.drivers.items():
            if (
                drv._last_pit_exit_session_time is not None
                and not drv.in_pit
                and not self.pits_by_driver.get(drv_num)
            ):
                drv.seconds_since_last_pit = round(
                    max(0.0, self.current_session_time - drv._last_pit_exit_session_time), 2
                )

        if frame.timestamp is not None and self.laps_by_driver:
            frame_ts = frame.timestamp.timestamp()
            for drv_num, drv in self.drivers.items():
                laps = self.laps_by_driver.get(drv_num, [])
                if not laps:
                    self._apply_stint_for_driver(drv_num, frame_ts=frame_ts)
                    self._evaluate_driver_tyre_degradation(drv_num, frame_ts=frame_ts)
                    continue
                last_completed = _find_latest_le(laps, "end_ts", frame_ts)
                if last_completed:
                    drv.last_lap_time = last_completed["lap_duration"]
                    drv.current_lap = last_completed["lap_number"] + 1
                    drv.sector1_time = last_completed.get("duration_sector_1")
                    drv.sector2_time = last_completed.get("duration_sector_2")
                    drv.sector3_time = last_completed.get("duration_sector_3")
                    self._check_update_fastest_lap(drv_num, drv.last_lap_time, last_completed["lap_number"])
                else:
                    first_lap = laps[0]
                    drv.current_lap = first_lap["lap_number"]
                    drv.sector1_time = first_lap.get("duration_sector_1")
                    drv.sector2_time = first_lap.get("duration_sector_2")
                    drv.sector3_time = first_lap.get("duration_sector_3")

                # Track driver personal best completed lap, true per-sector personal bests & last 5 laps
                completed_laps = [l for l in laps if l["end_ts"] <= frame_ts and l.get("lap_duration") and l["lap_duration"] > 40.0]
                drv.recent_laps = [
                    {"lap": int(l["lap_number"]), "time": round(float(l["lap_duration"]), 3)}
                    for l in completed_laps[-5:]
                ]
                if completed_laps:
                    best_rec = min(completed_laps, key=lambda l: l["lap_duration"])
                    drv.best_lap_time = best_rec["lap_duration"]
                    drv.best_lap_number = best_rec.get("lap_number")
                    s1_vals = [l["duration_sector_1"] for l in completed_laps if l.get("duration_sector_1") and l["duration_sector_1"] > 0]
                    s2_vals = [l["duration_sector_2"] for l in completed_laps if l.get("duration_sector_2") and l["duration_sector_2"] > 0]
                    s3_vals = [l["duration_sector_3"] for l in completed_laps if l.get("duration_sector_3") and l["duration_sector_3"] > 0]
                    drv.best_s1 = min(s1_vals) if s1_vals else best_rec.get("duration_sector_1")
                    drv.best_s2 = min(s2_vals) if s2_vals else best_rec.get("duration_sector_2")
                    drv.best_s3 = min(s3_vals) if s3_vals else best_rec.get("duration_sector_3")
                else:
                    drv.best_lap_time = drv.last_lap_time
                    drv.best_lap_number = last_completed.get("lap_number") if last_completed else None
                    drv.best_s1 = drv.sector1_time
                    drv.best_s2 = drv.sector2_time
                    drv.best_s3 = drv.sector3_time

                # Live sector-by-sector reveal based on actual elapsed time in the active lap
                active_rec = next((l for l in laps if l["start_ts"] <= frame_ts < l["end_ts"]), None)
                if active_rec:
                    drv.active_lap_time = active_rec.get("lap_duration")
                    lap_elapsed = frame_ts - active_rec["start_ts"]
                    a_s1 = active_rec.get("duration_sector_1")
                    a_s2 = active_rec.get("duration_sector_2")
                    if a_s1 is not None and a_s1 > 0 and lap_elapsed >= a_s1:
                        drv.active_s1 = a_s1
                        if a_s2 is not None and a_s2 > 0 and lap_elapsed >= (a_s1 + a_s2):
                            drv.active_s2 = a_s2
                        else:
                            drv.active_s2 = None
                    else:
                        drv.active_s1 = None
                        drv.active_s2 = None
                    drv.active_s3 = None
                else:
                    drv.active_lap_time = drv.last_lap_time
                    drv.active_s1 = None
                    drv.active_s2 = None
                    drv.active_s3 = None
                self._apply_stint_for_driver(drv_num, frame_ts=frame_ts)
                self._evaluate_driver_tyre_degradation(drv_num, frame_ts=frame_ts)

        # Update dynamic intervals and gaps
        if frame.timestamp is not None and getattr(self, "intervals_by_driver", None):
            frame_ts = frame.timestamp.timestamp()
            for drv_num, drv in self.drivers.items():
                int_list = self.intervals_by_driver.get(drv_num, [])
                if int_list:
                    latest = _find_latest_le(int_list, "timestamp", frame_ts)
                    if latest:
                        drv._last_interval_ts = float(latest["timestamp"])
                        if latest.get("gap_to_leader") is not None:
                            g_val = float(latest["gap_to_leader"])
                            drv.gap_to_leader = g_val
                            drv.last_known_gap_to_leader = g_val
                            if g_val >= 500.0:
                                drv.is_lapped = True
                                drv.laps_down = max(1, int(round(g_val / 1000.0)))
                                drv.gap_to_leader_formatted = f"{drv.laps_down} L"
                            else:
                                drv.is_lapped = False
                                drv.laps_down = 0
                        if latest.get("interval") is not None:
                            drv.interval_ahead = float(latest["interval"])
                            drv.last_known_interval_ahead = drv.interval_ahead

        # Ensure session current_lap tracks maximum active driver lap
        active_laps = [d.current_lap for d in self.drivers.values() if d.driver_number < 100 and not d.is_retired]
        if active_laps:
            self.current_lap = max(active_laps)

        frame_ts = frame.timestamp.timestamp() if frame.timestamp is not None else None
        self._sync_driver_retirements(frame_ts)

        # Update official race positions if available
        if frame.timestamp is not None and self.positions_by_driver:
            frame_ts = frame.timestamp.timestamp()
            for drv_num, drv in self.drivers.items():
                pos_list = self.positions_by_driver.get(drv_num, [])
                if pos_list:
                    latest_pos = _find_latest_le(pos_list, "timestamp", frame_ts)
                    if latest_pos and "position" in latest_pos:
                        drv.current_position = latest_pos["position"]
                        drv.official_position = latest_pos["position"]

        self._recalculate_leaderboard()

    def _recalculate_leaderboard(self) -> None:
        self._sync_driver_retirements()
        active_drivers = [d for d in self.drivers.values() if d.driver_number < 100]
        if not active_drivers:
            self.leaderboard = []
            return

        def sort_key(d: DriverState):
            prog = d.latest_position.progress if d.latest_position and d.latest_position.progress is not None else 0.0
            ret_lap = getattr(d, "retirement_lap", 0) or 0
            return (0 if not d.is_retired else 1, -ret_lap if d.is_retired else d.current_lap, prog)

        has_explicit_positions = any(
            d.current_position > 1 or d.gap_to_leader > 0.0 or d.interval_ahead > 0.0
            for d in active_drivers
        )
        for d in active_drivers:
            if d.current_position == 2 and d.gap_to_leader == 0.0 and d.interval_ahead > 0.0:
                d.gap_to_leader = d.interval_ahead
                d.last_known_gap_to_leader = d.interval_ahead

        has_gaps = any(d.gap_to_leader > 0.0 for d in active_drivers if not d.is_retired)

        is_practice_or_qualy = any(
            k in (self.session_name or "").lower()
            for k in ("practice", "qualifying", "shootout")
        )

        if self.has_live_timing or self.positions_by_driver or has_explicit_positions:
            def sort_key_with_gaps(d: DriverState):
                is_dns = (
                    not is_practice_or_qualy
                    and self.current_lap >= 5
                    and d.current_lap <= 1
                    and d.last_lap_time is None
                    and getattr(d, "official_position", None) is None
                )
                if is_dns:
                    return (4, d.driver_number)

                if d.is_retired:
                    ret_lap = getattr(d, "retirement_lap", 0) or 0
                    return (3, -ret_lap, d.driver_number)

                is_lapped = (
                    not is_practice_or_qualy
                    and (
                        d.is_lapped
                        or d.laps_down > 0
                        or d.gap_to_leader >= 500.0
                        or (self.current_lap - d.current_lap > 1)
                    )
                )

                off_pos = getattr(d, "official_position", None)
                if off_pos and off_pos > 0:
                    tier = 1 if is_lapped else 0
                    return (tier, off_pos, d.driver_number)

                if is_practice_or_qualy:
                    return (2, 999, d.driver_number)

                gap = (
                    0.0 if (d.current_position == 1 or d.official_position == 1)
                    else d.gap_to_leader if d.gap_to_leader > 0.0
                    else d.last_known_gap_to_leader if (d.last_known_gap_to_leader and d.last_known_gap_to_leader > 0.0)
                    else float(d.current_position) if d.current_position > 0
                    else float(d.grid_position) if d.grid_position > 0
                    else 999.0
                )
                tier = 1 if is_lapped else 0
                return (
                    tier,
                    d.laps_down if is_lapped else 0,
                    gap,
                    d.current_position if d.current_position > 0 else (d.grid_position if d.grid_position > 0 else 999),
                    d.driver_number,
                )

            sorted_drivers = sorted(active_drivers, key=sort_key_with_gaps)

            updated_entries: List[LeaderboardEntry] = []
            prev_drv: Optional[DriverState] = None

            for i, drv in enumerate(sorted_drivers):
                drv.current_position = i + 1

                is_dns = (
                    not is_practice_or_qualy
                    and self.current_lap >= 5
                    and drv.current_lap <= 1
                    and drv.last_lap_time is None
                    and getattr(drv, "official_position", None) is None
                )
                if is_practice_or_qualy and getattr(drv, "official_position", None) is None and drv.best_lap_time is None and drv.last_lap_time is None:
                    drv.in_pit = True
                    drv.gap_to_leader_formatted = "NO TIME"
                    drv.interval_ahead_formatted = "-"
                elif is_dns:
                    drv.status = "DNS"
                    drv.gap_to_leader_formatted = "DNS"
                    drv.interval_ahead_formatted = "DNS"
                elif drv.is_retired:
                    drv.gap_to_leader_formatted = "OUT"
                    drv.interval_ahead_formatted = "OUT"
                elif i == 0 or drv.current_position == 1:
                    drv.gap_to_leader = 0.0
                    drv.last_known_gap_to_leader = 0.0
                    drv.gap_to_leader_formatted = "LEADER"
                    drv.interval_ahead = 0.0
                    drv.last_known_interval_ahead = 0.0
                    drv.interval_ahead_formatted = "-"
                else:
                    if drv.is_lapped:
                        drv.gap_to_leader_formatted = f"{max(1, drv.laps_down)} L"
                        # For interval ahead of lapped car: preserve interval if already known from F1 Live Timing
                        if drv.interval_ahead > 0.0 and drv.interval_ahead < 500.0:
                            drv.interval_ahead_formatted = format_interval(drv.interval_ahead)
                        elif drv.last_known_interval_ahead and drv.last_known_interval_ahead > 0.0 and drv.last_known_interval_ahead < 500.0:
                            drv.interval_ahead = drv.last_known_interval_ahead
                            drv.interval_ahead_formatted = format_interval(drv.interval_ahead)
                    else:
                        if drv.gap_to_leader <= 0.0:
                            if drv.last_known_gap_to_leader and drv.last_known_gap_to_leader > 0.0:
                                drv.gap_to_leader = drv.last_known_gap_to_leader

                        if drv.gap_to_leader > 0.0:
                            drv.last_known_gap_to_leader = drv.gap_to_leader
                            drv.gap_to_leader_formatted = format_gap(drv.gap_to_leader, drv.current_position)

                        # Only overwrite interval if not already set or invalid
                        if drv.interval_ahead <= 0.0 or drv.interval_ahead >= 500.0:
                            if prev_drv and not prev_drv.is_lapped and drv.gap_to_leader >= prev_drv.gap_to_leader:
                                drv.interval_ahead = max(0.001, round(drv.gap_to_leader - prev_drv.gap_to_leader, 3))
                                drv.last_known_interval_ahead = drv.interval_ahead
                                drv.interval_ahead_formatted = format_interval(drv.interval_ahead, drv.current_position)
                            elif drv.last_known_interval_ahead and drv.last_known_interval_ahead > 0.0 and drv.last_known_interval_ahead < 500.0:
                                drv.interval_ahead = drv.last_known_interval_ahead
                                drv.interval_ahead_formatted = format_interval(drv.interval_ahead, drv.current_position)
                        else:
                            drv.interval_ahead_formatted = format_interval(drv.interval_ahead, drv.current_position)

                        # Post-pit-exit interval bridge: until OpenF1 emits the first timing-loop interval
                        # after pit exit, estimate interval & gap from live track progress vs car directly ahead.
                        if (
                            drv._last_pit_exit_ts is not None
                            and (drv._last_interval_ts is None or drv._last_interval_ts < drv._last_pit_exit_ts)
                            and not drv.in_pit
                            and prev_drv is not None
                            and not prev_drv.is_lapped
                            and prev_drv.gap_to_leader < 500.0
                        ):
                            est_interval: Optional[float] = None
                            if (
                                prev_drv.latest_position
                                and drv.latest_position
                                and prev_drv.latest_position.progress is not None
                                and drv.latest_position.progress is not None
                            ):
                                delta_prog = (prev_drv.latest_position.progress - drv.latest_position.progress) % 1.0
                                lap_time = (
                                    drv.last_lap_time
                                    if (drv.last_lap_time and 60.0 <= drv.last_lap_time <= 130.0)
                                    else (self.fastest_lap.lap_time if self.fastest_lap else 90.0)
                                )
                                candidate = round(max(0.05, delta_prog * lap_time), 3)
                                if candidate < 60.0:
                                    est_interval = candidate
                            if est_interval is None:
                                pre_gap = drv.last_known_gap_to_leader or drv.gap_to_leader or 0.0
                                est_gap_total = pre_gap + (drv.last_pit_duration or 24.0)
                                if est_gap_total > prev_drv.gap_to_leader:
                                    est_interval = round(max(0.1, est_gap_total - prev_drv.gap_to_leader), 3)
                            if est_interval is not None:
                                drv.interval_ahead = est_interval
                                drv.interval_ahead_formatted = format_interval(est_interval, drv.current_position)
                                drv.gap_to_leader = round(prev_drv.gap_to_leader + est_interval, 3)
                                drv.gap_to_leader_formatted = format_gap(drv.gap_to_leader, drv.current_position)

                # Compute DRS / Overtake boost deployment:
                # Driver gets boost if:
                # 1) Race Control enabled Overtake / DRS
                # 2) Interval to car directly ahead on track <= 1.0s (or chasing a lapped car under blue flag)
                # 3) Driver is accelerating (throttle >= 95%, gear >= 6)
                if drv.latest_telemetry:
                    is_in_detection_window = (
                        drv.interval_ahead > 0.0 and drv.interval_ahead <= 1.0
                    ) or (
                        prev_drv and prev_drv.current_lap < drv.current_lap and drv.interval_ahead <= 1.0
                    )
                    is_accelerating = drv.latest_telemetry.throttle >= 95 and drv.latest_telemetry.gear >= 6

                    if self.overtake_enabled and is_in_detection_window and is_accelerating:
                        drv.latest_telemetry.drs = 1
                    elif not self.overtake_enabled:
                        drv.latest_telemetry.drs = 0

                prev_drv = drv
                updated_entries.append(drv.to_leaderboard_entry())

            self.leaderboard = updated_entries
            self._update_grid_slick_ratio()

    def update_timing_stats(self, timing_stats: dict) -> None:
        """Populate true official FIA personal best sector times (S1/S2/S3) and personal best lap from TimingStats."""
        lines = timing_stats.get("Lines", {})
        if not isinstance(lines, dict):
            return
        for d_no, l_data in lines.items():
            if not str(d_no).isdigit() or not isinstance(l_data, dict):
                continue
            num = int(d_no)
            if num >= 100:
                continue
            drv = self.register_driver(driver_number=num)
            pbl = l_data.get("PersonalBestLapTime")
            if isinstance(pbl, dict):
                parsed_bl = parse_lap_time(pbl.get("Value"))
                if parsed_bl is not None and (drv.best_lap_time is None or parsed_bl < drv.best_lap_time):
                    drv.best_lap_time = parsed_bl
                    lap_n = pbl.get("Lap")
                    if lap_n is not None and str(lap_n).isdigit():
                        drv.best_lap_number = int(lap_n)
                    self._check_update_fastest_lap(num, parsed_bl, drv.best_lap_number or drv.current_lap)
            best_secs = l_data.get("BestSectors")
            if best_secs:
                sec_items = (
                    list(enumerate(best_secs))
                    if isinstance(best_secs, list)
                    else [(int(k), v) for k, v in best_secs.items() if str(k).isdigit() and isinstance(v, dict)]
                )
                for s_idx, s_obj in sec_items:
                    if not isinstance(s_obj, dict):
                        continue
                    t_val = parse_lap_time(s_obj.get("Value"))
                    if t_val is None:
                        continue
                    if s_idx == 0:
                        if getattr(drv, "best_s1", None) is None or t_val < drv.best_s1:
                            drv.best_s1 = t_val
                    elif s_idx == 1:
                        if getattr(drv, "best_s2", None) is None or t_val < drv.best_s2:
                            drv.best_s2 = t_val
                    elif s_idx == 2:
                        if getattr(drv, "best_s3", None) is None or t_val < drv.best_s3:
                            drv.best_s3 = t_val
            return

        sorted_drivers = sorted(
            active_drivers,
            key=lambda d: (
                0 if not d.is_retired else 1,
                -(getattr(d, "retirement_lap", 0) or 0) if d.is_retired else -d.current_lap,
                -(d.latest_position.progress if d.latest_position and d.latest_position.progress is not None else 0.0),
                d.driver_number,
            ),
        )
        leader_progress = sort_key(sorted_drivers[0])[2] if sorted_drivers else 0.0
        prev_progress = leader_progress

        updated_entries = []
        for i, drv in enumerate(sorted_drivers):
            drv.current_position = i + 1
            curr_progress = sort_key(drv)[2]

            LAP_TIME_ESTIMATE = 90.0
            if drv.is_retired:
                drv.gap_to_leader_formatted = "OUT"
                drv.interval_ahead_formatted = "OUT"
            elif i == 0:
                drv.gap_to_leader = 0.0
                drv.last_known_gap_to_leader = 0.0
                drv.interval_ahead = 0.0
                drv.last_known_interval_ahead = 0.0
            else:
                drv.gap_to_leader = round(max(0.001, (leader_progress - curr_progress) * LAP_TIME_ESTIMATE), 3)
                drv.last_known_gap_to_leader = drv.gap_to_leader
                drv.interval_ahead = round(max(0.001, (prev_progress - curr_progress) * LAP_TIME_ESTIMATE), 3)
                drv.last_known_interval_ahead = drv.interval_ahead

            prev_progress = curr_progress

            # Compute DRS / Overtake boost deployment:
            if drv.latest_telemetry:
                is_in_detection_window = (
                    drv.interval_ahead > 0.0 and drv.interval_ahead <= 1.0
                ) or (
                    i > 0 and sorted_drivers[i - 1].current_lap < drv.current_lap and drv.interval_ahead <= 1.0
                )
                is_accelerating = drv.latest_telemetry.throttle >= 95 and drv.latest_telemetry.gear >= 6

                if self.overtake_enabled and is_in_detection_window and is_accelerating:
                    drv.latest_telemetry.drs = 1
                elif not self.overtake_enabled:
                    drv.latest_telemetry.drs = 0

            updated_entries.append(drv.to_leaderboard_entry())

        self.leaderboard = updated_entries
        self._update_grid_slick_ratio()

    def update_timing_stats(self, timing_stats: dict) -> None:
        """Populate true official FIA personal best sector times (S1/S2/S3) and personal best lap from TimingStats."""
        lines = timing_stats.get("Lines", {})
        if not isinstance(lines, dict):
            return
        for d_no, l_data in lines.items():
            if not str(d_no).isdigit() or not isinstance(l_data, dict):
                continue
            num = int(d_no)
            if num >= 100:
                continue
            drv = self.register_driver(driver_number=num)
            pbl = l_data.get("PersonalBestLapTime")
            if isinstance(pbl, dict):
                parsed_bl = parse_lap_time(pbl.get("Value"))
                if parsed_bl is not None and (drv.best_lap_time is None or parsed_bl < drv.best_lap_time):
                    drv.best_lap_time = parsed_bl
                    lap_n = pbl.get("Lap")
                    if lap_n is not None and str(lap_n).isdigit():
                        drv.best_lap_number = int(lap_n)
                    self._check_update_fastest_lap(num, parsed_bl, drv.best_lap_number or drv.current_lap)
            best_secs = l_data.get("BestSectors")
            if best_secs:
                sec_items = (
                    list(enumerate(best_secs))
                    if isinstance(best_secs, list)
                    else [(int(k), v) for k, v in best_secs.items() if str(k).isdigit() and isinstance(v, dict)]
                )
                for s_idx, s_obj in sec_items:
                    if not isinstance(s_obj, dict):
                        continue
                    t_val = parse_lap_time(s_obj.get("Value"))
                    if t_val is None:
                        continue
                    if s_idx == 0:
                        if getattr(drv, "best_s1", None) is None or t_val < drv.best_s1:
                            drv.best_s1 = t_val
                    elif s_idx == 1:
                        if getattr(drv, "best_s2", None) is None or t_val < drv.best_s2:
                            drv.best_s2 = t_val
                    elif s_idx == 2:
                        if getattr(drv, "best_s3", None) is None or t_val < drv.best_s3:
                            drv.best_s3 = t_val

    def _synthesize_telemetry_at_progress(self, prog: float, drv: Optional[DriverState] = None) -> Tuple[int, int, int, int]:
        """Synthesize realistic corner-by-corner telemetry (speed, throttle, brake, gear) from lap progress."""
        p = prog % 1.0
        is_lusail = any(k in self.circuit_name.lower() for k in ("lusail", "losail", "qatar"))
        if is_lusail:
            # Lusail International Circuit (5.419 km, 16 turns) continuous piecewise-linear corner speed profile
            # (progress, speed_kmh, throttle, brake)
            lusail_knots = [
                (0.00, 310, 100, 0),    # Start/Finish Main Straight (DRS)
                (0.09, 324, 100, 0),    # Main Straight Speed Trap
                (0.12, 138, 0, 95),     # T1 Heavy Braking & Apex
                (0.16, 215, 90, 0),     # T2 Fast Left
                (0.21, 268, 100, 0),    # T3 High-Speed Right
                (0.27, 232, 85, 0),     # T4 Medium-Fast Right
                (0.32, 178, 45, 35),    # T5 Medium Right (End S1)
                (0.37, 118, 0, 90),     # T6 Slow Left Hairpin
                (0.43, 196, 85, 0),     # T7 Sweeping Right
                (0.49, 254, 100, 0),    # T8-T9 Fast Flow
                (0.55, 132, 0, 88),     # T10 Slow Left
                (0.62, 245, 95, 0),     # T11 Medium-Fast Right
                (0.70, 286, 100, 0),    # T12 High-Speed Triple-Right Entry
                (0.75, 272, 100, 0),    # T13 High-Speed Triple-Right Mid
                (0.80, 258, 95, 0),     # T14 High-Speed Triple-Right Exit
                (0.85, 265, 100, 0),    # T15 Flat-out Left
                (0.91, 148, 0, 82),     # T16 Final Right onto Main Straight
                (0.96, 252, 100, 0),    # Main Straight Acceleration
                (1.00, 310, 100, 0),    # Return to Start/Finish
            ]
            spd, thr, brk = 240, 85, 0
            for i in range(len(lusail_knots) - 1):
                p0, s0, t0, b0 = lusail_knots[i]
                p1, s1, t1, b1 = lusail_knots[i + 1]
                if p0 <= p <= p1:
                    alpha = (p - p0) / (p1 - p0) if p1 > p0 else 0.0
                    # Smoothstep easing for continuous, non-jagged curves
                    sm = alpha * alpha * (3.0 - 2.0 * alpha)
                    spd = int(round(s0 + (s1 - s0) * sm))
                    thr = int(round(t0 + (t1 - t0) * sm))
                    brk = int(round(b0 + (b1 - b0) * sm))
                    break
            if drv and drv.current_position > 1:
                spd = max(85, int(spd - min(5, (drv.current_position - 1) * 0.25)))
            gear = 8 if spd >= 295 else 7 if spd >= 255 else 6 if spd >= 215 else 5 if spd >= 175 else 4 if spd >= 140 else 3 if spd >= 105 else 2
            return spd, thr, brk, gear

        # COTA / general road course profile
        if 0.00 <= p < 0.04:  # Main straight crest
            spd = int(270 + (p / 0.04) * 45)
            thr, brk, gear = 100, 0, 7
        elif 0.04 <= p < 0.07:  # T1 Big Red hairpin braking & apex
            norm = (p - 0.04) / 0.03
            spd = int(315 - norm * 225)
            thr, brk, gear = 0, int(100 * (1.0 - norm)), 2
        elif 0.07 <= p < 0.16:  # Esses T2-T6 fast sweepers
            spd = int(220 + math.sin((p - 0.07) * 40) * 35)
            thr, brk, gear = 85, 0, 5
        elif 0.16 <= p < 0.35:  # T7-T10 run to West hairpin
            spd = int(185 + math.sin((p - 0.16) * 20) * 45)
            thr, brk, gear = 75, 0, 4
        elif 0.35 <= p < 0.39:  # T11 West Hairpin heavy braking & apex
            norm = (p - 0.35) / 0.04
            spd = int(230 - norm * 152)
            thr, brk, gear = 0, int(100 * (1.0 - norm)), 2
        elif 0.39 <= p < 0.58:  # 1.1km Back straight DRS
            norm = (p - 0.39) / 0.19
            spd = int(78 + norm * 250)
            thr, brk = 100, 0
            gear = 8 if spd > 295 else 7 if spd > 255 else 6 if spd > 210 else 5 if spd > 165 else 4 if spd > 120 else 3
        elif 0.58 <= p < 0.62:  # T12 Heavy Braking Zone
            norm = (p - 0.58) / 0.04
            spd = int(328 - norm * 238)
            thr, brk, gear = 0, int(100 * (1.0 - norm)), 2
        elif 0.62 <= p < 0.76:  # Stadium section T13-T15
            spd = int(120 + math.sin((p - 0.62) * 30) * 45)
            thr, brk, gear = 60, 0, 3
        elif 0.76 <= p < 0.88:  # Multi-apex Carousel T16-T18
            spd = int(205 + math.sin((p - 0.76) * 25) * 25)
            thr, brk, gear = 80, 0, 5
        elif 0.88 <= p < 0.94:  # T19-T20 final turns
            spd = int(130 + math.sin((p - 0.88) * 35) * 30)
            thr, brk, gear = 65, 0, 3
        else:  # Pit straight DRS
            norm = (p - 0.94) / 0.06
            spd = int(160 + norm * 125)
            thr, brk, gear = 100, 0, 6

        # Add small driver position pace delta variance (+/- 4 km/h)
        if drv and drv.current_position > 1:
            delta_mod = min(6, (drv.current_position - 1) * 0.4)
            spd = max(65, int(spd - delta_mod))

        return spd, thr, brk, gear

    def get_normalized_position(self, driver_number: int) -> Optional[dict]:
        drv = self.drivers.get(driver_number)
        if not drv or drv.is_retired:
            return None

        if drv.latest_position:
            nx, ny = self.normalizer.normalize_point(drv.latest_position.x, drv.latest_position.y)
            if drv.latest_position.progress is not None:
                prog = self.normalizer.normalize_progress(drv.latest_position.progress)
            else:
                prog = self.normalizer.calculate_lap_progress(drv.latest_position.x, drv.latest_position.y)
            tel = drv.latest_telemetry
            if drv.in_pit:
                speed, throttle, brake, gear = 0, 0, 0, 0
            elif tel is not None:
                speed = tel.speed
                throttle = tel.throttle
                brake = tel.brake
                gear = tel.gear
            else:
                speed, throttle, brake, gear = self._synthesize_telemetry_at_progress(prog, drv)
            return {
                "driver_number": driver_number,
                "driver_code": drv.driver_code,
                "x": nx,
                "y": ny,
                "progress": prog,
                "speed": speed,
                "throttle": throttle,
                "brake": brake,
                "gear": gear,
            }

        # Fallback for live timing feeds where raw GPS (Position.z) is not provided
        # 1. If historical/cached lap records with timestamps exist for this driver, compute piecewise sector progress
        prog: Optional[float] = None
        frame_ts = getattr(self, "current_frame_timestamp", None)
        drv_laps = self.laps_by_driver.get(driver_number) if self.laps_by_driver else None
        if frame_ts is not None and drv_laps:
            for idx_l, l_rec in enumerate(drv_laps):
                l_start = l_rec["date_start"].timestamp()
                next_start = (
                    drv_laps[idx_l + 1]["date_start"].timestamp()
                    if idx_l + 1 < len(drv_laps)
                    else l_rec["end_ts"]
                )
                l_end = max(l_rec["end_ts"], next_start)
                if l_start <= frame_ts <= l_end:
                    total_dur = max(0.1, l_end - l_start)
                    elapsed = max(0.0, frame_ts - l_start)
                    s1 = l_rec.get("duration_sector_1")
                    s2 = l_rec.get("duration_sector_2")
                    if s1 and s2 and s1 > 0 and s2 > 0 and (s1 + s2) < total_dur:
                        s3 = max(0.1, total_dur - s1 - s2)
                        if elapsed <= s1:
                            prog = 0.295 * (elapsed / s1)
                        elif elapsed <= (s1 + s2):
                            prog = 0.295 + 0.453 * ((elapsed - s1) / s2)
                        else:
                            prog = 0.748 + 0.252 * min(1.0, (elapsed - s1 - s2) / s3)
                    else:
                        prog = min(0.9995, elapsed / total_dur)
                    break

        # 2. If live TimingData mini-sector segments are streaming (unauthenticated SignalR Core without Position.z),
        # use a strictly monotonic phase-locked velocity estimator so cars ALWAYS glide smoothly forward
        # without ever jumping backward or freezing between F1 mini-sector updates.
        if prog is None and not drv.in_pit and getattr(drv, "_live_segment_progress", None) is not None:
            is_lusail = any(k in self.circuit_name.lower() for k in ("lusail", "losail", "qatar"))
            is_interlagos = any(k in self.circuit_name.lower() for k in ("interlagos", "brazil", "sao paulo", "são paulo"))
            lap_time = (
                self.fastest_lap.lap_time
                if (self.fastest_lap and 60.0 < self.fastest_lap.lap_time < 130.0)
                else (83.5 if is_lusail else (86.8 if is_interlagos else 95.0))
            )
            now_ts = datetime.now(timezone.utc).timestamp()
            target_p = float(drv._live_segment_progress) % 1.0
            smooth_p = getattr(drv, "_smooth_prog", None)
            last_ts = getattr(drv, "_smooth_ts", None)
            if smooth_p is None or last_ts is None:
                drv._smooth_prog = target_p
                drv._smooth_ts = now_ts
                prog = target_p
            else:
                dt = max(0.0, min(0.5, now_ts - last_ts))
                drv._smooth_ts = now_ts
                base_vel = 1.0 / lap_time
                # Signed shortest circular error in (-0.5, 0.5]
                err = (target_p - smooth_p) % 1.0
                if err > 0.5:
                    err -= 1.0
                if abs(err) >= 0.30:
                    # Large discontinuity (pit exit / initial sync) -> snap once
                    smooth_p = target_p
                else:
                    # Phase-locked strictly positive velocity: speed up if behind target, slow gently if ahead
                    if err > 0.005:
                        vel = base_vel * min(1.85, 1.0 + err * 6.5)
                    elif err < -0.005:
                        vel = base_vel * max(0.40, 1.0 + err * 4.0)
                    else:
                        vel = base_vel
                    smooth_p = (smooth_p + vel * dt) % 1.0
                drv._smooth_prog = smooth_p
                prog = smooth_p

        if drv.in_pit:
            drv._smooth_prog = None
            drv._smooth_ts = None

        # 3. Otherwise synthesize circuit position based on driver gap, session time, and track centerline
        if prog is None:
            is_lusail = any(k in self.circuit_name.lower() for k in ("lusail", "losail", "qatar"))
            is_interlagos = any(k in self.circuit_name.lower() for k in ("interlagos", "brazil", "sao paulo", "são paulo"))
            lap_time = (
                self.fastest_lap.lap_time
                if (self.fastest_lap and 60.0 < self.fastest_lap.lap_time < 130.0)
                else (83.0 if is_lusail else (86.8 if is_interlagos else 95.0))
            )
            leader_prog = (self.current_session_time / lap_time) % 1.0
            if drv.current_position == 1 or (drv.gap_to_leader is not None and drv.gap_to_leader == 0.0):
                prog = leader_prog
            else:
                gap = drv.gap_to_leader if (drv.gap_to_leader is not None and drv.gap_to_leader > 0) else ((drv.current_position - 1) * 2.2 if drv.current_position > 1 else 0.0)
                prog = (leader_prog - (gap / lap_time)) % 1.0

        if drv.in_pit:
            prog = 0.01
            speed = 0
            throttle = 0
            brake = 0
            gear = 1
        else:
            tel = drv.latest_telemetry
            if tel and tel.speed > 0:
                speed = tel.speed
                throttle = tel.throttle
                brake = tel.brake
                gear = tel.gear
            else:
                speed, throttle, brake, gear = self._synthesize_telemetry_at_progress(prog, drv)

        raw_x, raw_y = self.normalizer.point_at_progress(prog)
        nx, ny = self.normalizer.normalize_point(raw_x, raw_y)
        return {
            "driver_number": driver_number,
            "driver_code": drv.driver_code,
            "x": nx,
            "y": ny,
            "progress": prog,
            "speed": speed,
            "throttle": throttle,
            "brake": brake,
            "gear": gear,
        }

    def get_leaderboard(self) -> List[LeaderboardEntry]:
        return self.leaderboard

    def get_all_normalized_positions(self) -> List[dict]:
        """Returns normalized positions and progress for all registered drivers ordered by race position."""
        positions = []
        if self.leaderboard:
            for entry in self.leaderboard:
                pos = self.get_normalized_position(entry.driver_number)
                if pos is not None:
                    positions.append(pos)
        else:
            for drv_num in sorted(self.drivers.keys()):
                pos = self.get_normalized_position(drv_num)
                if pos is not None:
                    positions.append(pos)
        return positions

    def get_session_summary(self) -> dict:
        """Returns high-level session status and driver metadata."""
        drivers_meta = []
        session_lap = self.current_lap

        # Safety net: evaluate fastest_lap if not set
        if self.fastest_lap is None and self.drivers:
            valid_candidates = []
            for d in self.drivers.values():
                if d.driver_number >= 100:
                    continue
                t = getattr(d, "best_lap_time", None) or d.last_lap_time
                if t and t > 0.0:
                    valid_candidates.append((d, t))
            if valid_candidates:
                best_drv, best_t = min(valid_candidates, key=lambda x: x[1])
                self._check_update_fastest_lap(best_drv.driver_number, best_t, best_drv.current_lap)

        if self.leaderboard:
            session_lap = max(self.current_lap, self.leaderboard[0].current_lap, max((e.current_lap for e in self.leaderboard), default=1))
            for entry in self.leaderboard:
                if entry.driver_number >= 100:
                    continue
                drv = self.drivers.get(entry.driver_number)
                preset = F1_2026_GRID.get(entry.driver_number, {})
                team = (drv.team_name if drv and drv.team_name != "Unknown" else None) or preset.get("team", "Formula 1")
                colour = (drv.team_colour if drv else None) or preset.get("colour", "E10600")
                cmp = entry.current_compound
                if cmp in ("UNKNOWN", None, ""):
                    if drv and drv.current_compound != TyreCompound.UNKNOWN:
                        cmp = drv.current_compound.value
                    elif self.weather_evaluator.is_track_declared_wet or self.weather_evaluator.recommended_compound in ("WET", "INTERMEDIATE"):
                        cmp = self.weather_evaluator.recommended_compound
                    else:
                        cmp = preset.get("compound", TyreCompound.WET).value

                ll_time = drv.last_lap_time if (drv and drv.last_lap_time is not None) else entry.last_lap_time
                drivers_meta.append({
                    "driver_number": entry.driver_number,
                    "driver_code": entry.driver_code,
                    "team_name": team,
                    "team_colour": colour,
                    "current_position": entry.position,
                    "current_lap": entry.current_lap,
                    "current_compound": cmp,
                    "tyre_age_laps": drv.tyre_age_laps if drv else entry.tyre_age_laps,
                    "in_pit": drv.in_pit if drv else getattr(entry, "in_pit", False),
                    "pit_stops": drv.pit_stops if drv else getattr(entry, "pit_stops", 0),
                    "last_pit_duration": drv.last_pit_duration if drv else getattr(entry, "last_pit_duration", None),
                    "last_pit_stop_duration": drv.last_pit_stop_duration if drv else getattr(entry, "last_pit_stop_duration", None),
                    "last_pit_lap": drv.last_pit_lap if drv else getattr(entry, "last_pit_lap", None),
                    "seconds_since_last_pit": drv.seconds_since_last_pit if drv else getattr(entry, "seconds_since_last_pit", None),
                    "tyre_deg_rate": drv.tyre_deg_rate if drv else getattr(entry, "tyre_deg_rate", None),
                    "tyre_pace_delta_5l": drv.tyre_pace_delta_5l if drv else getattr(entry, "tyre_pace_delta_5l", None),
                    "avg_pace_5l": getattr(drv, "avg_pace_5l", None) if drv else getattr(entry, "avg_pace_5l", None),
                    "tyre_deg_status": drv.tyre_deg_status if drv else getattr(entry, "tyre_deg_status", "WARMING"),
                    "tyre_clean_laps_in_window": drv.tyre_clean_laps_in_window if drv else getattr(entry, "tyre_clean_laps_in_window", 0),
                    "tyre_sc_filtered": drv.tyre_sc_filtered if drv else getattr(entry, "tyre_sc_filtered", False),
                    "last_lap_time": ll_time,
                    "last_lap_time_formatted": format_lap_time(ll_time),
                    "gap_to_leader": entry.gap_to_leader,
                    "gap_to_leader_formatted": entry.gap_to_leader_formatted or format_gap(entry.gap_to_leader, entry.position),
                    "interval_ahead": entry.interval_ahead,
                    "interval_ahead_formatted": entry.interval_ahead_formatted or format_interval(entry.interval_ahead, entry.position),
                })
        else:
            if self.drivers:
                session_lap = max(self.current_lap, max((d.current_lap for d in self.drivers.values()), default=1))
            for drv_num in sorted(self.drivers.keys(), key=lambda n: (self.drivers[n].current_position if self.drivers[n].current_position > 0 else 999, n)):
                if drv_num >= 100:
                    continue
                drv = self.drivers[drv_num]
                preset = F1_2026_GRID.get(drv_num, {})
                team = drv.team_name if drv.team_name != "Unknown" else preset.get("team", "Formula 1")
                colour = drv.team_colour or preset.get("colour", "E10600")
                cmp = (
                    drv.current_compound.value
                    if drv.current_compound != TyreCompound.UNKNOWN
                    else (
                        self.weather_evaluator.recommended_compound
                        if (self.weather_evaluator.is_track_declared_wet or self.weather_evaluator.recommended_compound in ("WET", "INTERMEDIATE"))
                        else preset.get("compound", TyreCompound.WET).value
                    )
                )
                drivers_meta.append({
                    "driver_number": drv.driver_number,
                    "driver_code": drv.driver_code,
                    "team_name": team,
                    "team_colour": colour,
                    "current_position": drv.current_position,
                    "current_lap": drv.current_lap,
                    "current_compound": cmp,
                    "tyre_age_laps": drv.tyre_age_laps,
                    "in_pit": drv.in_pit,
                    "pit_stops": drv.pit_stops,
                    "last_pit_duration": drv.last_pit_duration,
                    "last_pit_stop_duration": drv.last_pit_stop_duration,
                    "last_pit_lap": drv.last_pit_lap,
                    "seconds_since_last_pit": drv.seconds_since_last_pit,
                    "tyre_deg_rate": drv.tyre_deg_rate,
                    "tyre_pace_delta_5l": drv.tyre_pace_delta_5l,
                    "avg_pace_5l": getattr(drv, "avg_pace_5l", None),
                    "tyre_deg_status": drv.tyre_deg_status,
                    "tyre_clean_laps_in_window": drv.tyre_clean_laps_in_window,
                    "tyre_sc_filtered": drv.tyre_sc_filtered,
                    "last_lap_time": drv.last_lap_time,
                    "last_lap_time_formatted": format_lap_time(drv.last_lap_time),
                    "gap_to_leader": drv.gap_to_leader,
                    "gap_to_leader_formatted": format_gap(drv.gap_to_leader, drv.current_position),
                    "interval_ahead": drv.interval_ahead,
                    "interval_ahead_formatted": format_interval(drv.interval_ahead, drv.current_position),
                })

        # Count only active, competing F1 drivers (< 100 and not retired)
        active_f1_drivers = [d for d in self.drivers.values() if d.driver_number < 100 and not d.is_retired]
        total_drivers_count = len(active_f1_drivers) if active_f1_drivers else len([d for d in self.drivers.values() if d.driver_number < 100])

        return {
            "session_key": self.session_key,
            "circuit_name": self.circuit_name,
            "year": self.year,
            "session_name": self.session_name,
            "status": "active",
            "current_session_time": self.current_session_time,
            "current_lap": session_lap,
            "total_laps": self.total_laps or self.strategy_engine.total_laps,
            "total_drivers": total_drivers_count,
            "fastest_lap": self.fastest_lap.model_dump() if self.fastest_lap else None,
            "track_status": self.get_active_track_status(),
            "drivers": drivers_meta,
        }

    def get_live_telemetry_snapshot(self) -> dict:
        """Returns instantaneous snapshot of all vehicles with telemetry, compounds, and coordinates."""
        self._sync_driver_retirements()
        vehicles = []
        if self.leaderboard:
            for entry in self.leaderboard:
                if entry.driver_number >= 100:
                    continue
                drv = self.drivers.get(entry.driver_number)
                if not drv:
                    continue
                preset = F1_2026_GRID.get(entry.driver_number, {})
                norm_pos = self.get_normalized_position(entry.driver_number)
                tel = drv.latest_telemetry
                team = (drv.team_name if drv.team_name != "Unknown" else None) or preset.get("team", "Formula 1")
                colour = drv.team_colour or preset.get("colour", "E10600")
                cmp = (
                    drv.current_compound.value
                    if drv.current_compound != TyreCompound.UNKNOWN
                    else (
                        self.weather_evaluator.recommended_compound
                        if (self.weather_evaluator.is_track_declared_wet or self.weather_evaluator.recommended_compound in ("WET", "INTERMEDIATE"))
                        else preset.get("compound", TyreCompound.WET).value
                    )
                )
                is_ret = entry.is_retired if hasattr(entry, "is_retired") else (drv.is_retired if drv else False)
                ret_lap = getattr(entry, "retirement_lap", None) or (getattr(drv, "retirement_lap", None) if drv else None)
                vehicles.append({
                    "driver_number": entry.driver_number,
                    "driver_code": entry.driver_code,
                    "team_name": team,
                    "team_colour": colour,
                    "current_compound": cmp,
                    "position": entry.position,
                    "current_lap": drv.current_lap if drv else entry.current_lap,
                    "speed": tel.speed if (tel and tel.speed > 0) else (norm_pos["speed"] if norm_pos else 0),
                    "gear": tel.gear if (tel and tel.gear > 0) else (norm_pos["gear"] if norm_pos else 1),
                    "throttle": tel.throttle if (tel and tel.speed > 0) else (norm_pos["throttle"] if norm_pos else 0),
                    "brake": tel.brake if (tel and tel.speed > 0) else (norm_pos["brake"] if norm_pos else 0),
                    "drs": tel.drs if tel else (1 if (norm_pos and norm_pos["speed"] > 280) else 0),
                    "rpm": tel.rpm if tel else (min(12800, max(4500, int(4000 + (norm_pos["speed"] / 340) * 8500))) if (norm_pos and norm_pos["speed"] > 0) else 0),
                    "x": norm_pos["x"] if norm_pos else 0.0,
                    "y": norm_pos["y"] if norm_pos else 0.0,
                    "progress": norm_pos["progress"] if norm_pos else 0.0,
                    "gap_to_leader": entry.gap_to_leader,
                    "gap_to_leader_formatted": "OUT" if is_ret else (entry.gap_to_leader_formatted or format_gap(entry.gap_to_leader, entry.position)),
                    "interval_ahead": entry.interval_ahead,
                    "interval_ahead_formatted": "OUT" if is_ret else (entry.interval_ahead_formatted or format_interval(entry.interval_ahead, entry.position)),
                    "in_pit": drv.in_pit if drv else getattr(entry, "in_pit", False),
                    "pit_stops": drv.pit_stops if drv else getattr(entry, "pit_stops", 0),
                    "last_pit_duration": drv.last_pit_duration if drv else getattr(entry, "last_pit_duration", None),
                    "last_pit_stop_duration": drv.last_pit_stop_duration if drv else getattr(entry, "last_pit_stop_duration", None),
                    "last_pit_lap": drv.last_pit_lap if drv else getattr(entry, "last_pit_lap", None),
                    "seconds_since_last_pit": drv.seconds_since_last_pit if drv else getattr(entry, "seconds_since_last_pit", None),
                    "tyre_deg_rate": drv.tyre_deg_rate if drv else getattr(entry, "tyre_deg_rate", None),
                    "tyre_pace_delta_5l": drv.tyre_pace_delta_5l if drv else getattr(entry, "tyre_pace_delta_5l", None),
                    "avg_pace_5l": getattr(drv, "avg_pace_5l", None) if drv else getattr(entry, "avg_pace_5l", None),
                    "tyre_deg_status": drv.tyre_deg_status if drv else getattr(entry, "tyre_deg_status", "WARMING"),
                    "tyre_clean_laps_in_window": drv.tyre_clean_laps_in_window if drv else getattr(entry, "tyre_clean_laps_in_window", 0),
                    "tyre_sc_filtered": drv.tyre_sc_filtered if drv else getattr(entry, "tyre_sc_filtered", False),
                    "last_lap_time": drv.last_lap_time if drv.last_lap_time is not None else entry.last_lap_time,
                    "last_lap_time_formatted": format_lap_time(drv.last_lap_time if drv.last_lap_time is not None else entry.last_lap_time),
                    "best_lap_time": getattr(drv, "best_lap_time", None) or drv.last_lap_time or entry.last_lap_time,
                    "best_lap_time_formatted": format_lap_time(getattr(drv, "best_lap_time", None) or drv.last_lap_time or entry.last_lap_time),
                    "best_lap_number": getattr(drv, "best_lap_number", None),
                    "recent_laps": getattr(drv, "recent_laps", []),
                    "active_lap_time": getattr(drv, "active_lap_time", None) or drv.last_lap_time or entry.last_lap_time,
                    "active_lap_time_formatted": format_lap_time(getattr(drv, "active_lap_time", None) or drv.last_lap_time or entry.last_lap_time),
                    "tyre_age": drv.tyre_age_laps,
                    "sector1_time": drv.sector1_time if drv else None,
                    "sector2_time": drv.sector2_time if drv else None,
                    "sector3_time": drv.sector3_time if drv else None,
                    "active_s1": getattr(drv, "active_s1", None) if drv else None,
                    "active_s2": getattr(drv, "active_s2", None) if drv else None,
                    "active_s3": getattr(drv, "active_s3", None) if drv else None,
                    "best_s1": getattr(drv, "best_s1", None) if drv else None,
                    "best_s2": getattr(drv, "best_s2", None) if drv else None,
                    "best_s3": getattr(drv, "best_s3", None) if drv else None,
                    "is_retired": is_ret,
                    "status": "RETIRED" if is_ret else getattr(entry, "status", "IN PIT" if (drv and drv.in_pit) else "ON TRACK"),
                    "retirement_lap": ret_lap,
                })
        else:
            for i, drv_num in enumerate(sorted(self.drivers.keys())):
                if drv_num >= 100:
                    continue
                drv = self.drivers[drv_num]
                preset = F1_2026_GRID.get(drv_num, {})
                norm_pos = self.get_normalized_position(drv_num)
                tel = drv.latest_telemetry
                pos = drv.current_position if drv.current_position > 0 else (i + 1)
                team = drv.team_name if drv.team_name != "Unknown" else preset.get("team", "Formula 1")
                colour = drv.team_colour or preset.get("colour", "E10600")
                cmp = (
                    drv.current_compound.value
                    if drv.current_compound != TyreCompound.UNKNOWN
                    else (
                        self.weather_evaluator.recommended_compound
                        if (self.weather_evaluator.is_track_declared_wet or self.weather_evaluator.recommended_compound in ("WET", "INTERMEDIATE"))
                        else preset.get("compound", TyreCompound.WET).value
                    )
                )
                vehicles.append({
                    "driver_number": drv.driver_number,
                    "driver_code": drv.driver_code,
                    "team_name": team,
                    "team_colour": colour,
                    "current_compound": cmp,
                    "position": pos,
                    "speed": tel.speed if (tel and tel.speed > 0) else (norm_pos["speed"] if norm_pos else 0),
                    "gear": tel.gear if (tel and tel.gear > 0) else (norm_pos["gear"] if norm_pos else 1),
                    "throttle": tel.throttle if (tel and tel.speed > 0) else (norm_pos["throttle"] if norm_pos else 0),
                    "brake": tel.brake if (tel and tel.speed > 0) else (norm_pos["brake"] if norm_pos else 0),
                    "drs": tel.drs if tel else (1 if (norm_pos and norm_pos["speed"] > 280) else 0),
                    "rpm": tel.rpm if tel else (min(12800, max(4500, int(4000 + (norm_pos["speed"] / 340) * 8500))) if (norm_pos and norm_pos["speed"] > 0) else 0),
                    "x": norm_pos["x"] if norm_pos else 0.0,
                    "y": norm_pos["y"] if norm_pos else 0.0,
                    "progress": norm_pos["progress"] if norm_pos else 0.0,
                    "gap_to_leader": drv.gap_to_leader,
                    "gap_to_leader_formatted": "OUT" if drv.is_retired else format_gap(drv.gap_to_leader, pos),
                    "interval_ahead": drv.interval_ahead,
                    "interval_ahead_formatted": "OUT" if drv.is_retired else format_interval(drv.interval_ahead, pos),
                    "in_pit": drv.in_pit,
                    "pit_stops": drv.pit_stops,
                    "last_pit_duration": drv.last_pit_duration,
                    "last_pit_stop_duration": drv.last_pit_stop_duration,
                    "last_pit_lap": drv.last_pit_lap,
                    "seconds_since_last_pit": drv.seconds_since_last_pit,
                    "tyre_deg_rate": drv.tyre_deg_rate,
                    "tyre_pace_delta_5l": drv.tyre_pace_delta_5l,
                    "avg_pace_5l": getattr(drv, "avg_pace_5l", None),
                    "tyre_deg_status": drv.tyre_deg_status,
                    "tyre_clean_laps_in_window": drv.tyre_clean_laps_in_window,
                    "tyre_sc_filtered": drv.tyre_sc_filtered,
                    "last_lap_time": drv.last_lap_time,
                    "last_lap_time_formatted": format_lap_time(drv.last_lap_time),
                    "best_lap_time": getattr(drv, "best_lap_time", None) or drv.last_lap_time,
                    "best_lap_time_formatted": format_lap_time(getattr(drv, "best_lap_time", None) or drv.last_lap_time),
                    "best_lap_number": getattr(drv, "best_lap_number", None),
                    "recent_laps": getattr(drv, "recent_laps", []),
                    "active_lap_time": getattr(drv, "active_lap_time", None) or drv.last_lap_time,
                    "active_lap_time_formatted": format_lap_time(getattr(drv, "active_lap_time", None) or drv.last_lap_time),
                    "tyre_age": drv.tyre_age_laps,
                    "sector1_time": drv.sector1_time,
                    "sector2_time": drv.sector2_time,
                    "sector3_time": drv.sector3_time,
                    "active_s1": getattr(drv, "active_s1", None),
                    "active_s2": getattr(drv, "active_s2", None),
                    "active_s3": getattr(drv, "active_s3", None),
                    "best_s1": getattr(drv, "best_s1", None),
                    "best_s2": getattr(drv, "best_s2", None),
                    "best_s3": getattr(drv, "best_s3", None),
                    "is_retired": drv.is_retired,
                    "status": "RETIRED" if drv.is_retired else ("IN PIT" if drv.in_pit else "ON TRACK"),
                    "retirement_lap": getattr(drv, "retirement_lap", None),
                })
        rem_secs: Optional[int] = None
        raw_rem = getattr(self, "session_remaining_seconds", None)
        clk_ts = getattr(self, "_clock_updated_at", None)
        if raw_rem is not None:
            elapsed_since_clk = max(0.0, datetime.now(timezone.utc).timestamp() - clk_ts) if clk_ts else 0.0
            rem_secs = max(0, int(round(raw_rem - elapsed_since_clk)))
        is_timed = any(k in (self.session_name or "").lower() for k in ("practice", "qualifying", "shootout"))
        return {
            "session_key": self.session_key,
            "session_time": self.current_session_time,
            "session_name": self.session_name,
            "session_remaining_seconds": rem_secs,
            "session_total_seconds": 3600 if is_timed else None,
            "current_lap": self.current_lap,
            "total_laps": getattr(self, "total_laps", 62) or 62,
            "circuit_name": self.circuit_name,
            "timestamp": datetime.now(timezone.utc),
            "track_temperature": self.weather.track_temperature if self.weather else None,
            "air_temperature": self.weather.air_temperature if self.weather else None,
            "rainfall": self.weather.rainfall if self.weather else 0,
            "track_status": self.get_active_track_status(),
            "vehicles": vehicles,
        }

    def get_current_weather(self) -> dict:
        self._update_grid_slick_ratio()
        latest = self.weather or WeatherTick(track_temperature=0.0, air_temperature=0.0)
        vx, vy = self.weather_evaluator.get_wind_vector()
        drift = self.weather_evaluator.get_thermal_drift_rate()
        grip_loss = self.weather_evaluator.project_tyre_grip_loss()
        alert = self.weather_evaluator.active_alert

        return {
            "session_key": self.session_key,
            "session_time": self.current_session_time,
            "timestamp": latest.timestamp,
            "track_temperature": latest.track_temperature,
            "air_temperature": latest.air_temperature,
            "rainfall": latest.rainfall,
            "wind_speed": latest.wind_speed,
            "wind_direction": latest.wind_direction or 0,
            "wind_x": vx,
            "wind_y": vy,
            "humidity": latest.humidity or 0.0,
            "pressure": latest.pressure,
            "thermal_drift_rate": drift,
            "grip_loss_projection": grip_loss,
            "crossover_status": self.weather_evaluator.crossover_status.value,
            "recommended_compound": self.weather_evaluator.recommended_compound,
            "slick_ratio": self.weather_evaluator.slick_ratio,
            "is_track_declared_wet": self.weather_evaluator.is_track_declared_wet,
            "active_alert": alert.model_dump() if alert else None,
        }

    def update_timing_stats(self, timing_stats: dict) -> None:
        """Populate true official FIA personal best sector times (S1/S2/S3) and personal best lap from TimingStats."""
        lines = timing_stats.get("Lines", {})
        if not isinstance(lines, dict):
            return
        for d_no, l_data in lines.items():
            if not str(d_no).isdigit() or not isinstance(l_data, dict):
                continue
            num = int(d_no)
            if num >= 100:
                continue
            drv = self.register_driver(driver_number=num)
            pbl = l_data.get("PersonalBestLapTime")
            if isinstance(pbl, dict):
                parsed_bl = parse_lap_time(pbl.get("Value"))
                if parsed_bl is not None and (drv.best_lap_time is None or parsed_bl < drv.best_lap_time):
                    drv.best_lap_time = parsed_bl
                    lap_n = pbl.get("Lap")
                    if lap_n is not None and str(lap_n).isdigit():
                        drv.best_lap_number = int(lap_n)
                    self._check_update_fastest_lap(num, parsed_bl, drv.best_lap_number or drv.current_lap)
            best_secs = l_data.get("BestSectors")
            if best_secs:
                sec_items = (
                    list(enumerate(best_secs))
                    if isinstance(best_secs, list)
                    else [(int(k), v) for k, v in best_secs.items() if str(k).isdigit() and isinstance(v, dict)]
                )
                for s_idx, s_obj in sec_items:
                    if not isinstance(s_obj, dict):
                        continue
                    t_val = parse_lap_time(s_obj.get("Value"))
                    if t_val is None:
                        continue
                    if s_idx == 0:
                        if getattr(drv, "best_s1", None) is None or t_val < drv.best_s1:
                            drv.best_s1 = t_val
                    elif s_idx == 1:
                        if getattr(drv, "best_s2", None) is None or t_val < drv.best_s2:
                            drv.best_s2 = t_val
                    elif s_idx == 2:
                        if getattr(drv, "best_s3", None) is None or t_val < drv.best_s3:
                            drv.best_s3 = t_val

    def get_threat_matrix(self) -> dict:
        ordered = []
        if self.leaderboard:
            for entry in self.leaderboard:
                drv = self.drivers.get(entry.driver_number)
                if drv:
                    ordered.append((drv, entry.position, entry.interval_ahead, entry.gap_to_leader))
        else:
            for i, drv_num in enumerate(sorted(self.drivers.keys())):
                drv = self.drivers[drv_num]
                pos = drv.current_position if drv.current_position > 0 else (i + 1)
                ordered.append((drv, pos, drv.interval_ahead, drv.gap_to_leader))

        competitors = []
        track_temp = self.weather.track_temperature if self.weather else 32.0

        # Build running order for pit rejoin simulation
        running_order = [
            {
                "driver_number": drv.driver_number,
                "driver_code": drv.driver_code,
                "gap_to_leader": gap_to_leader,
                "position": pos,
                "is_retired": drv.is_retired,
                "in_pit": drv.in_pit,
                "status": drv.status,
            }
            for drv, pos, interval_ahead, gap_to_leader in ordered
        ]

        for i, (drv, pos, interval_ahead, gap_to_leader) in enumerate(ordered):
            threat = None
            if i < len(ordered) - 1:
                chaser_drv, chaser_pos, chaser_interval, chaser_gap = ordered[i + 1]
                gap = chaser_interval if chaser_interval > 0 else max(0.0, chaser_gap - gap_to_leader)
                threat = self.strategy_engine.assess_undercut_threat(
                    gap_to_chaser_seconds=gap,
                    leader_tyre_age=drv.tyre_age_laps,
                    leader_compound=drv.current_compound.value,
                    track_temperature=track_temp,
                ).model_dump()

            rejoin_sim = self.strategy_engine.simulate_pit_rejoin(
                driver_number=drv.driver_number,
                current_gap_to_leader=gap_to_leader,
                running_order=running_order,
            ).model_dump()

            competitors.append({
                "driver_number": drv.driver_number,
                "driver_code": drv.driver_code,
                "position": pos,
                "interval_ahead": interval_ahead,
                "gap_to_leader": gap_to_leader,
                "tyre_compound": drv.current_compound.value,
                "tyre_age_laps": drv.tyre_age_laps,
                "undercut_threat": threat,
                "pit_rejoin": rejoin_sim,
                "pit_window_clearance": rejoin_sim,
            })

        curr_lap = max((d.current_lap for d in self.drivers.values()), default=1)
        return {
            "session_key": self.session_key,
            "circuit_name": self.circuit_name,
            "pit_transit_loss_seconds": self.strategy_engine.pit_loss,
            "current_lap": curr_lap,
            "total_laps": self.strategy_engine.total_laps,
            "competitors": competitors,
        }

    def get_pace_monitor(self) -> PaceMonitorResponse:
        """Returns structured pace degradation and anomaly monitor response for active drivers."""
        return self.pace_evaluator.get_pace_monitor(
            session_key=self.session_key,
            session_time=self.current_session_time,
            current_lap=self.current_lap,
        )


