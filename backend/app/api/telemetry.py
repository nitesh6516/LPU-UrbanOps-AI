import asyncio
import random
from datetime import datetime
from typing import List

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
from sqlalchemy import func

from ..database import get_db
from ..models.telemetry import Telemetry

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])

# In‑memory set of active WebSocket connections
_connections: List[WebSocket] = []

# ---------------------------------------------------------------------------
# REST endpoints (simple stubs – will return stored rows)
# ---------------------------------------------------------------------------
@router.get("/")
def get_latest(db: Session = Depends(get_db)):
    """Return the most recent telemetry record for each segment/metric."""
    # Very simple query – fetch last row per (segment_id, metric)
    subquery = (
        db.query(Telemetry.segment_id, Telemetry.metric, func.max(Telemetry.timestamp).label("mx"))
        .group_by(Telemetry.segment_id, Telemetry.metric)
        .subquery()
    )
    rows = (
        db.query(Telemetry)
        .join(
            subquery,
            (Telemetry.segment_id == subquery.c.segment_id)
            & (Telemetry.metric == subquery.c.metric)
            & (Telemetry.timestamp == subquery.c.mx),
        )
        .all()
    )
    return [
        {
            "segment_id": r.segment_id,
            "metric": r.metric,
            "value": r.value,
            "timestamp": r.timestamp.isoformat(),
        }
        for r in rows
    ]

@router.get("/history")
def get_history(limit: int = 100, db: Session = Depends(get_db)):
    """Return the most recent *limit* telemetry rows (global ordering)."""
    rows = db.query(Telemetry).order_by(Telemetry.timestamp.desc()).limit(limit).all()
    return [
        {
            "segment_id": r.segment_id,
            "metric": r.metric,
            "value": r.value,
            "timestamp": r.timestamp.isoformat(),
        }
        for r in rows
    ]

# ---------------------------------------------------------------------------
# WebSocket endpoint
# ---------------------------------------------------------------------------
@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    _connections.append(ws)
    try:
        while True:
            # Keep connection alive – client may send pings (ignore payload)
            await ws.receive_text()
    except WebSocketDisconnect:
        if ws in _connections:
            _connections.remove(ws)

# ---------------------------------------------------------------------------
# Background simulation
# ---------------------------------------------------------------------------
SEGMENT_IDS = list(range(1, 13))  # 12 campus segments
METRICS = {
    "temperature": (15.0, 30.0),
    "occupancy": (0, 200),
    "electricity": (0.0, 500.0),
    "network_latency": (10, 200),
}

async def start_simulation():
    """Continuously generate random telemetry and broadcast to WS clients.

    This function is started once on FastAPI startup (see main.py).
    """
    while True:
        # Random sleep 2‑5 seconds
        await asyncio.sleep(random.uniform(2, 5))
        # Pick a random segment and metric
        segment = random.choice(SEGMENT_IDS)
        metric, (low, high) = random.choice(list(METRICS.items()))
        value = round(random.uniform(low, high), 2)
        ts = datetime.utcnow()
        record = Telemetry(
            segment_id=segment,
            metric=metric,
            value=value,
            timestamp=ts,
        )
        # Insert into DB (use a new session each iteration)
        from ..database import SessionLocal
        db: Session = SessionLocal()
        try:
            db.add(record)
            db.commit()
        finally:
            db.close()
        # Broadcast JSON to all WS connections
        payload = {
            "segment_id": segment,
            "metric": metric,
            "value": value,
            "timestamp": ts.isoformat(),
        }
        dead: List[WebSocket] = []
        for ws in _connections:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            _connections.remove(ws)
