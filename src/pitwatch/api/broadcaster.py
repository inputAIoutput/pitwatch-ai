import asyncio
from datetime import datetime, timezone
from typing import Set
from fastapi import WebSocket, WebSocketDisconnect
from pitwatch.api.schemas import PositionsStreamMessage, VehiclePositionPayload
from pitwatch.state.session import LiveSessionState


class PositionBroadcaster:
    """Manages connected WebSocket clients and emits position arrays at 2-5Hz."""

    def __init__(self, session_state: LiveSessionState):
        self.session_state = session_state
        self.active_connections: Set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self.active_connections.discard(websocket)

    def build_positions_payload(self) -> dict:
        raw_positions = self.session_state.get_all_normalized_positions()
        payloads = []
        for p in raw_positions:
            d_num = p["driver_number"]
            drv = self.session_state.drivers.get(d_num)
            tel = drv.latest_telemetry if drv else None
            payloads.append(
                VehiclePositionPayload(
                    driver_number=d_num,
                    driver_code=p["driver_code"],
                    x=round(p["x"], 4),
                    y=round(p["y"], 4),
                    progress=round(p["progress"], 4),
                    speed=tel.speed if tel else p.get("speed", 0),
                    throttle=tel.throttle if tel else 0,
                    brake=tel.brake if tel else 0,
                    gear=tel.gear if tel else 0,
                )
            )
        msg = PositionsStreamMessage(
            type="positions",
            session_time=round(self.session_state.current_session_time, 3),
            timestamp=datetime.now(timezone.utc).isoformat(),
            positions=payloads,
        )
        return msg.model_dump()

    async def stream_to_client(self, websocket: WebSocket, interval: float = 0.2) -> None:
        """Emits position packets to a connected client at `interval` seconds."""
        await self.connect(websocket)
        try:
            while True:
                payload = self.build_positions_payload()
                await websocket.send_json(payload)
                await asyncio.sleep(interval)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            self.disconnect(websocket)
