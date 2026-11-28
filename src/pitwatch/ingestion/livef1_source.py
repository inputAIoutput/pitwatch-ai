import asyncio
import base64
import json
import os
import threading
import time
import zlib
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional
import requests

from pitwatch.models.frame import (
    CarPositionTick,
    ReplayFrame,
    TelemetryTick,
    WeatherTick,
)
from pitwatch.state.session import LiveSessionState

try:
    from livef1.adapters.realtime_client import RealF1Client
    from livef1.data_processing.etl import function_map
    LIVEF1_AVAILABLE = True
except ImportError:
    LIVEF1_AVAILABLE = False
    RealF1Client = None
    function_map = {}

try:
    from signalrcore.hub_connection_builder import HubConnectionBuilder
    SIGNALRCORE_AVAILABLE = True
except ImportError:
    SIGNALRCORE_AVAILABLE = False
    HubConnectionBuilder = None


class LiveF1Source:
    """Streams real-time Formula 1 session data using official F1 SignalR Core / LiveF1 feed."""

    TOPICS = [
        "Position.z",
        "CarData.z",
        "WeatherData",
        "RaceControlMessages",
        "TrackStatus",
        "TeamRadio",
        "SessionInfo",
        "ExtrapolatedClock",
        "DriverList",
        "CurrentTyres",
        "TimingData",
        "TimingAppData",
        "TimingStats",
        "LapCount",
    ]

    def __init__(
        self,
        session_key: int = 0,
        driver_numbers: Optional[List[int]] = None,
        token: Optional[str] = None,
        f1_cookie: Optional[str] = None,
        poll_interval: float = 0.2,
    ):
        self.session_key = session_key
        self.driver_numbers = driver_numbers
        self.token = token
        self.f1_cookie = f1_cookie or os.environ.get("F1_COOKIE")
        self.poll_interval = poll_interval
        self.state: Optional[LiveSessionState] = None
        self.is_running = True
        self.is_live = True
        self.session_time = 0.0
        self.session_path: str = ""
        self._queue: asyncio.Queue = asyncio.Queue()
        self._client = None
        self._client_thread = None
        self._pending_pos_timers: List[asyncio.TimerHandle] = []
        self._pending_car_timers: List[asyncio.TimerHandle] = []
        self._last_pos_utc: str = ""
        self._last_car_utc: str = ""

    def bind_state(self, state: LiveSessionState) -> None:
        self.state = state

    def stop(self) -> None:
        self.is_running = False

    def enqueue_batch(self, records: Dict[str, List[Dict[str, Any]]]) -> None:
        """Enqueue parsed LiveF1 batch for asynchronous consumption."""
        self._queue.put_nowait(records)

    def resolve_auth_token(self) -> Optional[str]:
        """Resolves the F1 TV subscription JWT token from CLI, env vars, cookies, or FastF1 store."""
        # 1. Explicit token
        if self.token and self.token.strip():
            return self.token.strip()

        # 2. Environment variables
        for env_k in ("F1_TOKEN", "F1_SUBSCRIPTION_TOKEN"):
            val = os.environ.get(env_k)
            if val and val.strip():
                return val.strip()

        # 3. Extract from cookie if provided
        cookie_str = self.f1_cookie or os.environ.get("F1_COOKIE")
        if cookie_str:
            extracted = self._extract_token_from_cookie(cookie_str)
            if extracted:
                return extracted

        # 4. Check FastF1 stored authentication token (~/AppData/Local/fastf1/f1auth.json)
        try:
            from fastf1.internals.f1auth import AUTH_DATA_FILE
            if AUTH_DATA_FILE.exists():
                stored = AUTH_DATA_FILE.read_text(encoding="utf-8").strip()
                if stored:
                    return stored
        except Exception:
            pass

        return None

    @staticmethod
    def _extract_token_from_cookie(cookie_str: str) -> Optional[str]:
        """Extract subscription JWT token from raw string or loginSession cookie."""
        clean = cookie_str.strip()
        if clean.startswith("ey") and clean.count(".") == 2:
            return clean

        import urllib.parse
        for part in clean.split(";"):
            part = part.strip()
            if part.startswith("loginSession="):
                val = part[len("loginSession="):]
                try:
                    decoded = urllib.parse.unquote(val)
                    data = json.loads(decoded)
                    tok = data.get("data", {}).get("subscriptionToken")
                    if tok:
                        return tok
                except Exception:
                    pass
            elif part.startswith("subscriptionToken="):
                return part[len("subscriptionToken="):]
        return None

    def process_records_batch(self, records: Dict[str, List[Dict[str, Any]]]) -> Optional[ReplayFrame]:
        """Transform LiveF1 parsed record dictionary into a PitWatch ReplayFrame."""
        positions: List[CarPositionTick] = []
        telemetry: List[TelemetryTick] = []
        latest_weather: Optional[WeatherTick] = None

        # 1. Parse Positions (Position.z)
        pos_list = records.get("Position.z", [])
        for p in pos_list:
            drv_no_str = p.get("DriverNo")
            if drv_no_str is None:
                continue
            try:
                drv_no = int(drv_no_str)
            except ValueError:
                continue

            if drv_no >= 100 or (self.driver_numbers and drv_no not in self.driver_numbers):
                continue

            if "X" in p and "Y" in p:
                positions.append(
                    CarPositionTick(
                        driver_number=drv_no,
                        x=float(p["X"]),
                        y=float(p["Y"]),
                        z=float(p.get("Z", 0.0)),
                    )
                )

        # 2. Parse Telemetry (CarData.z)
        car_list = records.get("CarData.z", [])
        for c in car_list:
            drv_no_str = c.get("DriverNo")
            if drv_no_str is None:
                continue
            try:
                drv_no = int(drv_no_str)
            except ValueError:
                continue

            if drv_no >= 100 or (self.driver_numbers and drv_no not in self.driver_numbers):
                continue

            telemetry.append(
                TelemetryTick(
                    driver_number=drv_no,
                    speed=int(c.get("speed", 0)),
                    rpm=int(c.get("rpm", 0)),
                    throttle=int(c.get("throttle", 0)),
                    brake=int(c.get("brake", 0)),
                    gear=int(c.get("n_gear", 0)),
                    drs=int(c.get("drs", 0)),
                )
            )

        # 3. Parse Weather (WeatherData)
        wx_list = records.get("WeatherData", [])
        if wx_list:
            w = wx_list[-1]
            rainfall_val = str(w.get("Rainfall", "0")).strip().lower()
            rainfall_int = 1 if rainfall_val in ("1", "true", "yes") else 0
            latest_weather = WeatherTick(
                track_temperature=float(w.get("TrackTemp", 0.0)),
                air_temperature=float(w.get("AirTemp", 0.0)),
                rainfall=rainfall_int,
                wind_speed=float(w.get("WindSpeed", 0.0)),
                wind_direction=int(float(w.get("WindDirection", 0))),
                humidity=float(w.get("Humidity", 0.0)),
                pressure=float(w.get("Pressure", 1013.25)),
                timestamp=datetime.now(timezone.utc),
            )

        # 4. Parse Driver List (DriverList)
        driver_list = records.get("DriverList", [])
        if self.state and driver_list:
            self.state.update_driver_list(driver_list)

        # 5. Parse Session Info (SessionInfo)
        session_info = records.get("SessionInfo", [])
        if self.state and session_info:
            for s_info in session_info:
                self.state.update_session_info(s_info)

        # 5b. Parse ExtrapolatedClock (live session countdown)
        ext_clock = records.get("ExtrapolatedClock", [])
        if self.state and ext_clock and hasattr(self.state, "update_extrapolated_clock"):
            for clk in ext_clock:
                if isinstance(clk, dict):
                    self.state.update_extrapolated_clock(clk)

        # 6. Parse Track Status (TrackStatus)
        track_status = records.get("TrackStatus", [])
        if self.state and track_status:
            for ts in track_status:
                if not isinstance(ts, dict):
                    continue
                status_code = str(ts.get("Status", "")).strip()
                msg_str = str(ts.get("Message", "")).upper().strip()
                if status_code == "1" or msg_str in ("ALLCLEAR", "ALL CLEAR", "CLEAR", "GREEN"):
                    self.state.add_race_control_message({
                        "Message": "TRACK CLEAR",
                        "Flag": "CLEAR",
                        "Scope": "Track",
                        "Category": "Flag",
                    })
                elif status_code == "2" or msg_str == "YELLOW":
                    self.state.add_race_control_message({
                        "Message": "YELLOW FLAG",
                        "Flag": "YELLOW",
                        "Scope": "Track",
                        "Category": "Flag",
                    })
                elif status_code == "4" or "SCDEPLOYED" in msg_str or msg_str == "SAFETY CAR":
                    self.state.add_race_control_message({
                        "Message": "SAFETY CAR DEPLOYED",
                        "Flag": "YELLOW",
                        "Scope": "Track",
                        "Category": "SafetyCar",
                        "Status": "DEPLOYED",
                    })
                elif status_code == "5" or "RED" in msg_str:
                    self.state.add_race_control_message({
                        "Message": f"TRACK STATUS {status_code}: {msg_str or 'RED FLAG - SESSION SUSPENDED / DELAYED'}",
                        "Flag": "RED",
                        "Scope": "Track",
                        "Category": "Flag",
                    })
                elif status_code == "6" or "VSCDEPLOYED" in msg_str:
                    self.state.add_race_control_message({
                        "Message": "VIRTUAL SAFETY CAR DEPLOYED",
                        "Flag": "YELLOW",
                        "Scope": "Track",
                        "Category": "SafetyCar",
                        "Status": "DEPLOYED",
                    })
                elif status_code == "7" or "VSCENDING" in msg_str:
                    self.state.add_race_control_message({
                        "Message": "VIRTUAL SAFETY CAR ENDING",
                        "Flag": "YELLOW",
                        "Scope": "Track",
                        "Category": "SafetyCar",
                        "Status": "ENDING",
                    })

        # 7. Parse Race Control (RaceControlMessages)
        rcm_list = records.get("RaceControlMessages", [])
        if self.state and rcm_list:
            if isinstance(rcm_list, dict):
                raw_inner = rcm_list.get("Messages", rcm_list)
                rcm_items = list(raw_inner.values()) if isinstance(raw_inner, dict) else (raw_inner if isinstance(raw_inner, list) else [rcm_list])
            else:
                rcm_items = rcm_list
            for rcm in rcm_items:
                if not isinstance(rcm, dict):
                    continue
                if "Messages" in rcm:
                    inner = rcm["Messages"]
                    sub_items = list(inner.values()) if isinstance(inner, dict) else (inner if isinstance(inner, list) else [])
                    for sub in sub_items:
                        if isinstance(sub, dict):
                            self.state.add_race_control_message(sub)
                else:
                    self.state.add_race_control_message(rcm)

        # 8. Parse Current Tyres (CurrentTyres)
        tyres_list = records.get("CurrentTyres", [])
        if self.state and tyres_list:
            for t in tyres_list:
                d_no = t.get("DriverNo") or t.get("RacingNumber")
                compound = str(t.get("Compound", "")).upper()
                if d_no and str(d_no).isdigit() and compound:
                    num = int(d_no)
                    if num in self.state.drivers:
                        self.state.drivers[num].set_compound(compound)
                    else:
                        self.state.register_driver(driver_number=num)
                        self.state.drivers[num].set_compound(compound)

        # 9. Parse Timing App Data (TimingAppData)
        timing_app_list = records.get("TimingAppData", [])
        if self.state and timing_app_list:
            for ta in timing_app_list:
                if isinstance(ta, dict):
                    self.state.update_timing_app_data(ta)

        # 9b. Parse Timing Stats (official Personal Best Sectors S1/S2/S3 & Personal Best Lap)
        timing_stats_list = records.get("TimingStats", [])
        if self.state and timing_stats_list and hasattr(self.state, "update_timing_stats"):
            for ts_item in timing_stats_list:
                if isinstance(ts_item, dict):
                    self.state.update_timing_stats(ts_item)

        # 10. Parse Lap Count (LapCount)
        lap_count_list = records.get("LapCount", [])
        if self.state and lap_count_list:
            for lc in lap_count_list:
                if isinstance(lc, dict):
                    self.state.update_lap_count(lc)

        # 11. Parse Timing Data (TimingData)
        timing_list = records.get("TimingData", [])
        if self.state and timing_list:
            for item in timing_list:
                if isinstance(item, dict):
                    if "DriverNo" in item or "RacingNumber" in item:
                        self.state.update_timing_record(item)
                    elif "Lines" in item and isinstance(item["Lines"], dict):
                        for d_no, l_data in item["Lines"].items():
                            if isinstance(l_data, dict):
                                self.state.update_timing_line(str(d_no), l_data)
            self.state._recalculate_leaderboard()

        # 5. Parse Team Radio (TeamRadio)
        radio_list = records.get("TeamRadio", [])
        if radio_list:
            for r in radio_list:
                drv_no_str = r.get("RacingNumber") or r.get("DriverNo")
                path = r.get("Path", "")
                utc = r.get("Utc", "")
                if self.state and path:
                    if not hasattr(self.state, "team_radios"):
                        self.state.team_radios = []
                    self.state.team_radios.append({
                        "driver_number": int(drv_no_str) if drv_no_str and str(drv_no_str).isdigit() else None,
                        "path": path,
                        "utc": utc,
                        "captured_at": datetime.now(timezone.utc).isoformat(),
                    })
                    print(f"[PitWatch AI] [RADIO] Driver #{drv_no_str} Team Radio captured: {path}")

        self.session_time += self.poll_interval
        now_ts = datetime.now(timezone.utc)

        frame = ReplayFrame(
            session_time=self.session_time,
            timestamp=now_ts,
            positions=positions,
            telemetry=telemetry,
            weather=latest_weather,
        )

        if self.state:
            self.state.ingest_frame(frame)

        return frame

    def _start_signalrcore_client(self, loop: asyncio.AbstractEventLoop, token: Optional[str]) -> None:
        """Connects directly to F1 SignalR Core endpoint using websockets with session stickiness and authToken."""
        import websockets

        async def _ws_loop():
            while self.is_running:
                try:
                    s = requests.Session()
                    negotiate_params = {}
                    if token:
                        negotiate_params["authToken"] = token

                    negotiate_url = "https://livetiming.formula1.com/signalrcore/negotiate"
                    headers = {
                        "User-Agent": "BestHTTP",
                        "Accept-Encoding": "gzip, identity",
                    }
                    if self.f1_cookie:
                        headers["Cookie"] = self.f1_cookie

                    r = s.post(negotiate_url, params=negotiate_params, headers=headers, timeout=10)
                    if r.status_code != 200:
                        print(f"[PitWatch AI] [WARN] SignalR Core negotiate returned HTTP {r.status_code}: {r.text}")
                        await asyncio.sleep(2.0)
                        continue
                    data = r.json()
                    conn_id = data.get("connectionId")
                    if not conn_id:
                        await asyncio.sleep(2.0)
                        continue

                    cookie_str = "; ".join(f"{k}={v}" for k, v in s.cookies.items())
                    ws_headers = {"User-Agent": "BestHTTP"}
                    if cookie_str:
                        ws_headers["Cookie"] = cookie_str

                    ws_url = f"wss://livetiming.formula1.com/signalrcore?id={conn_id}"
                    if token:
                        ws_url += f"&authToken={token}"

                    print("[PitWatch AI] Connecting to official Formula 1 Live Timing SignalR Core stream...")
                    async with websockets.connect(ws_url, additional_headers=ws_headers) as ws:
                        # 1. Send protocol handshake
                        await ws.send(json.dumps({"protocol": "json", "version": 1}) + chr(0x1e))
                        await ws.recv()

                        # 2. Subscribe to topics
                        sub_msg = json.dumps({
                            "type": 1,
                            "invocationId": "0",
                            "target": "Subscribe",
                            "arguments": [self.TOPICS]
                        }) + chr(0x1e)
                        await ws.send(sub_msg)
                        print("[PitWatch AI] [CONNECTED] Connected to Formula 1 Live Timing SignalR Core stream!")

                        # 3. Stream continuously using async for (avoids ws.recv() cancellation on fragmented frames)
                        async for raw in ws:
                            if not self.is_running:
                                break
                            for part in raw.split(chr(0x1e)):
                                if not part.strip():
                                    continue
                                try:
                                    msg = json.loads(part)
                                except Exception:
                                    continue

                                # Handle ping
                                if msg.get("type") == 6:
                                    await ws.send(json.dumps({"type": 6}) + chr(0x1e))
                                    continue

                                # Handle initial snapshot
                                if msg.get("type") == 3:
                                    result = msg.get("result", {})
                                    if isinstance(result, dict):
                                        for t, p in result.items():
                                            self._parse_and_enqueue_topic(loop, t, p, None)

                                # Handle live invocation feed
                                elif msg.get("type") == 1 and msg.get("target") == "feed":
                                    args = msg.get("arguments", [])
                                    if isinstance(args, list) and len(args) >= 2:
                                        t = args[0]
                                        p = args[1]
                                        ts = args[2] if len(args) > 2 else None
                                        self._parse_and_enqueue_topic(loop, t, p, ts)
                except Exception as e:
                    if not self.is_running:
                        break
                    print(f"[PitWatch AI] [WARN] F1 Live Timing stream interrupted ({e}). Reconnecting in 2s...")
                    await asyncio.sleep(2.0)

        try:
            asyncio.run(_ws_loop())
        except Exception as e:
            print(f"[PitWatch AI] [WARN] SignalR Core worker terminated: {e}")

    def _parse_and_enqueue_topic(self, loop: asyncio.AbstractEventLoop, topic: str, payload: Any, ts: Any) -> None:
        """Parses raw SignalR payload for a given topic using LiveF1 ETL function_map with fallback adaptation."""
        if topic == "SessionInfo" and isinstance(payload, dict):
            if "Path" in payload:
                self.session_path = payload["Path"]

        enqueued = False
        # Direct base64+zlib decoding for Position.z and CarData.z with strict chronological sub-frame pacing
        if topic == "Position.z" and isinstance(payload, str):
            try:
                dec = json.loads(zlib.decompress(base64.b64decode(payload), -zlib.MAX_WBITS).decode("utf-8"))
                pos_entries = dec.get("Position", [])
                if isinstance(pos_entries, list) and pos_entries:
                    # Keep only strictly newer entries in chronological order
                    fresh_entries = []
                    for entry in pos_entries:
                        e_utc = str(entry.get("Timestamp") or "")
                        if e_utc and self._last_pos_utc and e_utc <= self._last_pos_utc:
                            continue
                        fresh_entries.append((e_utc, entry))
                    if fresh_entries:
                        if fresh_entries[-1][0]:
                            self._last_pos_utc = fresh_entries[-1][0]
                        step = min(0.22, 0.78 / max(1, len(fresh_entries)))

                        def _schedule_pos(batch_items, dt_step):
                            # Cancel any stale delayed sub-frames from previous bundle so timers NEVER interleave
                            for h in self._pending_pos_timers:
                                h.cancel()
                            self._pending_pos_timers.clear()
                            for idx, (_, entry) in enumerate(batch_items):
                                cars = entry.get("Entries", {})
                                if not isinstance(cars, dict):
                                    continue
                                recs = []
                                for d_no, coords in cars.items():
                                    if isinstance(coords, dict) and "X" in coords and "Y" in coords:
                                        recs.append({
                                            "DriverNo": str(d_no),
                                            "X": float(coords["X"]),
                                            "Y": float(coords["Y"]),
                                            "Z": float(coords.get("Z", 0.0)),
                                            "Status": coords.get("Status", ""),
                                        })
                                if recs:
                                    if idx == 0:
                                        self.enqueue_batch({"Position.z": recs})
                                    else:
                                        self._pending_pos_timers.append(
                                            loop.call_later(idx * dt_step, self.enqueue_batch, {"Position.z": recs})
                                        )

                        loop.call_soon_threadsafe(_schedule_pos, fresh_entries, step)
                    enqueued = True
            except Exception:
                pass
            if enqueued:
                return

        if topic == "CarData.z" and isinstance(payload, str):
            try:
                dec = json.loads(zlib.decompress(base64.b64decode(payload), -zlib.MAX_WBITS).decode("utf-8"))
                car_entries = dec.get("Entries", [])
                if isinstance(car_entries, list) and car_entries:
                    fresh_entries = []
                    for entry in car_entries:
                        e_utc = str(entry.get("Utc") or "")
                        if e_utc and self._last_car_utc and e_utc <= self._last_car_utc:
                            continue
                        fresh_entries.append((e_utc, entry))
                    if fresh_entries:
                        if fresh_entries[-1][0]:
                            self._last_car_utc = fresh_entries[-1][0]
                        step = min(0.22, 0.78 / max(1, len(fresh_entries)))

                        def _schedule_car(batch_items, dt_step):
                            for h in self._pending_car_timers:
                                h.cancel()
                            self._pending_car_timers.clear()
                            for idx, (_, entry) in enumerate(batch_items):
                                cars = entry.get("Cars", {})
                                if not isinstance(cars, dict):
                                    continue
                                recs = []
                                for d_no, c_obj in cars.items():
                                    ch = c_obj.get("Channels", {}) if isinstance(c_obj, dict) else {}
                                    if not isinstance(ch, dict):
                                        continue
                                    raw_thr = int(ch.get("4", 0) or 0)
                                    raw_brk = int(ch.get("5", 0) or 0)
                                    raw_drs = int(ch.get("45", 0) or 0)
                                    thr = 0 if raw_thr >= 104 else max(0, min(100, raw_thr))
                                    brk = 0 if raw_brk >= 104 else max(0, min(100, raw_brk))
                                    drs = 1 if raw_drs >= 10 else 0
                                    recs.append({
                                        "DriverNo": str(d_no),
                                        "rpm": int(ch.get("0", 0) or 0),
                                        "speed": int(ch.get("2", 0) or 0),
                                        "n_gear": int(ch.get("3", 0) or 0),
                                        "throttle": thr,
                                        "brake": brk,
                                        "drs": drs,
                                    })
                                if recs:
                                    if idx == 0:
                                        self.enqueue_batch({"CarData.z": recs})
                                    else:
                                        self._pending_car_timers.append(
                                            loop.call_later(idx * dt_step, self.enqueue_batch, {"CarData.z": recs})
                                        )

                        loop.call_soon_threadsafe(_schedule_car, fresh_entries, step)
                    enqueued = True
            except Exception:
                pass
            if enqueued:
                return

        # Pass raw TimingData / TimingAppData / WeatherData / ExtrapolatedClock directly so
        # Practice fields (TimeDiffToFastest, Sectors, Segments, Speeds) and incremental diffs are preserved.
        raw_direct_topics = {"TimingData", "TimingAppData", "TimingStats", "ExtrapolatedClock", "WeatherData"}
        if topic not in raw_direct_topics and function_map and topic in function_map:
            try:
                recs = list(function_map[topic]([(ts, payload)], sessionKey=self.session_key, session_path=self.session_path))
                if recs:
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: recs})
                    enqueued = True
            except Exception:
                pass

        if not enqueued:
            if topic in ("WeatherData", "ExtrapolatedClock"):
                if isinstance(payload, dict):
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: [payload]})
                elif isinstance(payload, list):
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: payload})
            elif topic == "DriverList":
                items = []
                if isinstance(payload, dict):
                    for k, v in payload.items():
                        if isinstance(v, dict):
                            item = dict(v)
                            item.setdefault("RacingNumber", k)
                            items.append(item)
                elif isinstance(payload, list):
                    items = payload
                if items:
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: items})
            elif topic == "RaceControlMessages":
                msgs = []
                if isinstance(payload, dict) and "Messages" in payload:
                    raw_m = payload["Messages"]
                    msgs = list(raw_m.values()) if isinstance(raw_m, dict) else (raw_m if isinstance(raw_m, list) else [])
                elif isinstance(payload, list):
                    msgs = payload
                elif isinstance(payload, dict):
                    msgs = [payload]
                if msgs:
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: msgs})
            elif topic == "SessionInfo" and isinstance(payload, dict):
                loop.call_soon_threadsafe(self.enqueue_batch, {topic: [payload]})
            elif topic == "CurrentTyres":
                tyres = []
                if isinstance(payload, dict):
                    raw = payload.get("Tyres", payload)
                    if isinstance(raw, dict):
                        for k, v in raw.items():
                            if isinstance(v, dict):
                                tyres.append({"DriverNo": k, "Compound": v.get("Compound")})
                if tyres:
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: tyres})
            elif topic in ("TrackStatus", "TimingAppData", "TimingData", "TimingStats", "LapCount"):
                if isinstance(payload, dict):
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: [payload]})
                elif isinstance(payload, list):
                    loop.call_soon_threadsafe(self.enqueue_batch, {topic: payload})

    def _start_legacy_client(self, loop: asyncio.AbstractEventLoop) -> None:
        """Fallback to RealF1Client legacy SignalR client."""
        try:
            self._client = RealF1Client(topics=self.TOPICS)
            if self.f1_cookie:
                self._client.headers["Cookie"] = self.f1_cookie

            @self._client.callback("pitwatch_collector")
            async def on_records(records):
                loop.call_soon_threadsafe(self.enqueue_batch, records)

            print("[PitWatch AI] Connecting to legacy Formula 1 SignalR stream...")
            self._client.run()
        except Exception as e:
            print(f"[PitWatch AI] [WARN] Legacy SignalR error: {e}")

    def _start_signalr_client(self, loop: asyncio.AbstractEventLoop) -> None:
        """Start SignalR client in background thread (SignalR Core preferred)."""
        token = self.resolve_auth_token()
        if not token:
            print(
                "[PitWatch AI] [INFO] No F1 TV subscription token found.\n"
                "  To authenticate with F1 TV:\n"
                "    1) Run: .\\.venv\\Scripts\\python.exe -m fastf1 auth f1tv --authenticate\n"
                "    2) Or pass --f1-cookie / --token on CLI.\n"
                "  Attempting connection..."
            )

        if SIGNALRCORE_AVAILABLE:
            self._start_signalrcore_client(loop, token)
        elif LIVEF1_AVAILABLE:
            self._start_legacy_client(loop)
        else:
            print("[PitWatch AI] [WARN] Neither signalrcore nor livef1 packages are installed.")

    async def stream_frames(self, loop: bool = False) -> AsyncIterator[ReplayFrame]:
        """Stream frames to state and subscribers."""
        loop = asyncio.get_running_loop()

        # If running in live mode without manual batches, spawn SignalR client thread
        if (SIGNALRCORE_AVAILABLE or LIVEF1_AVAILABLE) and self._queue.empty() and self.is_running:
            self._client_thread = threading.Thread(
                target=self._start_signalr_client, args=(loop,), daemon=True
            )
            self._client_thread.start()

        while self.is_running:
            try:
                batch = await asyncio.wait_for(self._queue.get(), timeout=self.poll_interval)
                frame = self.process_records_batch(batch)
                if frame:
                    yield frame
            except asyncio.TimeoutError:
                await asyncio.sleep(self.poll_interval)
                continue
            except Exception:
                await asyncio.sleep(self.poll_interval)
                continue

