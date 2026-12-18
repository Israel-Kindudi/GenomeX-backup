# vps/api/routes/websocket.py
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends, Query
from jose import JWTError, jwt
from typing import Set
import asyncio
import json
import logging

from ..config import settings

router = APIRouter()
logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self):
        self.active: Set[WebSocket] = set()
        self._lock = asyncio.Lock()
    
    async def connect(self, ws: WebSocket):
        await ws.accept()
        async with self._lock:
            self.active.add(ws)
        logger.info(f"WS connected; total={len(self.active)}")
    
    async def disconnect(self, ws: WebSocket):
        async with self._lock:
            self.active.discard(ws)
        logger.info(f"WS disconnected; total={len(self.active)}")
    
    async def broadcast(self, message: dict):
        dead = []
        for ws in list(self.active):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.disconnect(ws)


manager = ConnectionManager()


@router.websocket("/signals")
async def signals_ws(
    websocket: WebSocket,
    token: str = Query(..., description="JWT or API key"),
):
    """
    WebSocket stream of live signals.
    Client authenticates via query param (?token=JWT_OR_API_KEY).
    
    Receives: {"type": "signal", "payload": {...}}
              {"type": "heartbeat"}
    """
    # Authenticate before accepting
    try:
        jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except JWTError:
        # Try as API key
        from ..db.session import AsyncSessionLocal
        from ..db.models import APIKey
        from ..security import hash_api_key
        from sqlalchemy import select
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(APIKey).where(
                    APIKey.hashed_key == hash_api_key(token),
                    APIKey.active == True,
                )
            )
            if result.scalar_one_or_none() is None:
                await websocket.close(code=1008, reason="Unauthorized")
                return
    
    await manager.connect(websocket)
    
    # Heartbeat loop
    heartbeat_task = asyncio.create_task(_heartbeat(websocket))
    
    try:
        while True:
            # Keep connection open; we don't expect incoming messages
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    finally:
        heartbeat_task.cancel()
        await manager.disconnect(websocket)


async def _heartbeat(ws: WebSocket):
    while True:
        await asyncio.sleep(30)
        try:
            await ws.send_json({"type": "heartbeat", "ts": asyncio.get_event_loop().time()})
        except Exception:
            return


# Called by the signal generator (Celery task or live loop)
async def push_signal(signal: dict):
    await manager.broadcast({"type": "signal", "payload": signal})