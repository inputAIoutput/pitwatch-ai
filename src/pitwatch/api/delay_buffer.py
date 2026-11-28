import asyncio
import time
from bisect import bisect_right
from collections import deque
from typing import Deque, List, Optional, Tuple
from pitwatch.state.session import LiveSessionState


class LiveDelayBuffer:
    """Read-side circular snapshot buffer (DVR time-shift) for synchronizing live telemetry with TV broadcasts.

    LiveSessionState always runs at real-time (T = now). When enabled, this buffer passively
    captures lightweight snapshots of API payloads into bounded ring buffers (up to max_delay_seconds).
    When disabled or delay_seconds == 0.0, all getters return None for a zero-overhead live bypass.
    """

    def __init__(
        self,
        session_state: LiveSessionState,
        max_delay_seconds: float = 60.0,
        delay_seconds: float = 0.0,
        enabled: bool = True,
        capture_interval: float = 0.2,
    ):
        self.session_state = session_state
        self.max_delay_seconds = max(1.0, float(max_delay_seconds))
        self.enabled = bool(enabled)
        self.delay_seconds = (
            max(0.0, min(self.max_delay_seconds, float(delay_seconds)))
            if self.enabled
            else 0.0
        )
        self.capture_interval = max(0.05, float(capture_interval))

        # Timestamped ring buffers: (monotonic_ts, payload)
        self._positions: Deque[Tuple[float, dict]] = deque()
        self._telemetry: Deque[Tuple[float, dict]] = deque()
        self._weather: Deque[Tuple[float, dict]] = deque()
        self._session_summary: Deque[Tuple[float, dict]] = deque()
        self._race_control: Deque[Tuple[float, Tuple[float, List[dict]]]] = deque()

        self._tick_counter: int = 0
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False

    def _evict_expired(self, buf: Deque, cutoff: float) -> None:
        while len(buf) > 1 and buf[0][0] < cutoff:
            buf.popleft()

    def _lookup(self, buf: Deque, target_ts: float):
        if not buf:
            return None
        timestamps = [entry[0] for entry in buf]
        idx = bisect_right(timestamps, target_ts) - 1
        if idx < 0:
            # Buffer is still warming up — hold at earliest captured snapshot
            return buf[0][1]
        return buf[idx][1]

    def capture_tick(self, now_ts: Optional[float] = None, force_all: bool = False) -> None:
        """Captures snapshots from LiveSessionState at the given monotonic timestamp."""
        if not self.enabled:
            return

        now = time.monotonic() if now_ts is None else float(now_ts)
        cutoff = now - (self.max_delay_seconds + 5.0)
        tick = self._tick_counter
        self._tick_counter += 1

        # Lazy import to avoid circular dependency with PositionBroadcaster
        from pitwatch.api.broadcaster import PositionBroadcaster

        # 1. Positions every tick (5 Hz at 0.2s interval)
        pos_payload = PositionBroadcaster(self.session_state).build_positions_payload()
        self._positions.append((now, pos_payload))
        self._evict_expired(self._positions, cutoff)

        # 2. Live telemetry snapshot every 2nd tick (2.5 Hz = 0.4s)
        if force_all or tick % 2 == 0:
            tel_payload = self.session_state.get_live_telemetry_snapshot()
            self._telemetry.append((now, tel_payload))
            self._evict_expired(self._telemetry, cutoff)

        # 3. Session summary & race control every 5th tick (1 Hz = 1.0s)
        if force_all or tick % 5 == 0:
            summary_payload = self.session_state.get_session_summary()
            self._session_summary.append((now, summary_payload))
            self._evict_expired(self._session_summary, cutoff)

            rc_msgs = [dict(m) for m in self.session_state.get_race_control_messages()]
            self._race_control.append((now, (self.session_state.current_session_time, rc_msgs)))
            self._evict_expired(self._race_control, cutoff)

        # 4. Weather every 10th tick (0.5 Hz = 2.0s)
        if force_all or tick % 10 == 0:
            wx_payload = self.session_state.get_current_weather()
            self._weather.append((now, wx_payload))
            self._evict_expired(self._weather, cutoff)

    def _is_delay_active(self) -> bool:
        return self.enabled and self.delay_seconds > 0.0

    def get_positions(self, now_ts: Optional[float] = None) -> Optional[dict]:
        if not self._is_delay_active():
            return None
        now = time.monotonic() if now_ts is None else float(now_ts)
        return self._lookup(self._positions, now - self.delay_seconds)

    def get_telemetry(self, now_ts: Optional[float] = None) -> Optional[dict]:
        if not self._is_delay_active():
            return None
        now = time.monotonic() if now_ts is None else float(now_ts)
        return self._lookup(self._telemetry, now - self.delay_seconds)

    def get_weather(self, now_ts: Optional[float] = None) -> Optional[dict]:
        if not self._is_delay_active():
            return None
        now = time.monotonic() if now_ts is None else float(now_ts)
        return self._lookup(self._weather, now - self.delay_seconds)

    def get_session_summary(self, now_ts: Optional[float] = None) -> Optional[dict]:
        if not self._is_delay_active():
            return None
        now = time.monotonic() if now_ts is None else float(now_ts)
        return self._lookup(self._session_summary, now - self.delay_seconds)

    def get_race_control(self, now_ts: Optional[float] = None) -> Optional[Tuple[float, List[dict]]]:
        if not self._is_delay_active():
            return None
        now = time.monotonic() if now_ts is None else float(now_ts)
        return self._lookup(self._race_control, now - self.delay_seconds)

    def get_buffered_seconds(self, now_ts: Optional[float] = None) -> float:
        if not self.enabled or not self._positions:
            return 0.0
        oldest_ts = self._positions[0][0]
        latest_ts = self._positions[-1][0] if now_ts is None else max(float(now_ts), self._positions[-1][0])
        span = max(0.0, latest_ts - oldest_ts)
        return round(min(self.max_delay_seconds, span), 1)

    def get_status(self, now_ts: Optional[float] = None) -> dict:
        buffered = self.get_buffered_seconds(now_ts=now_ts)
        is_buffering = bool(
            self.enabled
            and self.delay_seconds > 0.0
            and buffered < (self.delay_seconds - 0.5)
        )
        return {
            "enabled": self.enabled,
            "delay_seconds": round(self.delay_seconds, 2),
            "max_delay_seconds": round(self.max_delay_seconds, 2),
            "buffered_seconds": buffered,
            "is_buffering": is_buffering,
        }

    def set_delay(self, delay_seconds: float, now_ts: Optional[float] = None) -> dict:
        if not self.enabled:
            self.delay_seconds = 0.0
            return self.get_status(now_ts=now_ts)
        clamped = max(0.0, min(self.max_delay_seconds, float(delay_seconds)))
        self.delay_seconds = round(clamped, 1)
        return self.get_status(now_ts=now_ts)

    def clear(self) -> None:
        self._positions.clear()
        self._telemetry.clear()
        self._weather.clear()
        self._session_summary.clear()
        self._race_control.clear()
        self._tick_counter = 0

    async def _record_loop(self) -> None:
        while self._running:
            try:
                self.capture_tick()
            except Exception:
                pass
            await asyncio.sleep(self.capture_interval)

    def start(self) -> None:
        if not self.enabled or self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._record_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
