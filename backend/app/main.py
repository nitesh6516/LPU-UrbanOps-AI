# FastAPI entry point

import asyncio
import os
import random
from datetime import datetime, timedelta

os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .database import Base, engine, SessionLocal
from .api import health, auth, telemetry, campus, models, lof, aws

app = FastAPI(title="LPU UrbanOps AI", version="0.2.0")

# CORS – allow frontend on localhost:5173
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(telemetry.router)
app.include_router(campus.router)
app.include_router(models.router)
app.include_router(lof.router)
app.include_router(aws.router)

SEGMENT_NAMES = [
    ("Block 14 – Innovation Hub", "AI & Robotics Research Wing"),
    ("Block 29 – Central Library", "Main Academic Knowledge Center"),
    ("Block 32 – CSE Complex", "High-Density Computing Labs"),
    ("Block 34 – Engineering Plaza", "Lecture & Simulation Halls"),
    ("Block 38 – Administrative Core", "University Command & Operations"),
    ("Block 42 – Unipolis Arena", "Auditorium & Campus Event Grid"),
    ("Block 45 – Hostel Sector A", "Residential Power & HVAC Node"),
    ("Block 48 – Hostel Sector B", "Smart Water & Metering Zone"),
    ("Block 52 – Uni-Hospital", "Critical Care Backup Substation"),
    ("Block 55 – Sports Complex", "Outdoor Grid & Lighting Array"),
    ("Block 58 – Solar Microgrid", "Campus Renewable Inverter Hub"),
    ("Block 60 – Main Gate Transit", "Autonomous Shuttle & Traffic Gate"),
]


@app.on_event("startup")
async def startup_event():
    Base.metadata.create_all(bind=engine)
    from .models.campus import CampusSegment
    from .models.telemetry import Telemetry
    from .models.user import User
    from .services.auth import get_password_hash

    db = SessionLocal()
    try:
        if db.query(CampusSegment).count() == 0:
            segments = [
                CampusSegment(
                    id=idx,
                    name=name,
                    description=desc,
                    normal_ranges='{"temperature": [18, 29], "occupancy": [10, 175], "electricity": [50, 420], "network_latency": [10, 120]}',
                )
                for idx, (name, desc) in enumerate(SEGMENT_NAMES, start=1)
            ]
            db.add_all(segments)
            db.commit()

        # Seed default operator account if 'admin' does not exist
        if not db.query(User).filter(User.username == "admin").first():
            demo_user = User(
                username="admin",
                email="admin@lpu.edu",
                hashed_password=get_password_hash("admin123"),
                is_active=True,
                is_superuser=True,
            )
            db.add(demo_user)
            db.commit()

        # Seed initial baseline telemetry so dashboard & 3D twin populate immediately
        if db.query(Telemetry).count() < 48:
            now = datetime.utcnow()
            baseline = []
            for seg_id in range(1, 13):
                for offset_min in (10, 5, 0):
                    ts = now - timedelta(minutes=offset_min)
                    temp = round(random.uniform(19.0, 28.5) + (11.0 if seg_id in (3, 11) and offset_min == 0 else 0.0), 2)
                    occ = round(random.uniform(25, 165), 2)
                    elec = round(random.uniform(90.0, 390.0) + (140.0 if seg_id == 9 and offset_min == 0 else 0.0), 2)
                    lat = round(random.uniform(12.0, 85.0) + (135.0 if seg_id == 6 and offset_min == 0 else 0.0), 2)
                    baseline.extend([
                        Telemetry(segment_id=seg_id, metric="temperature", value=temp, timestamp=ts),
                        Telemetry(segment_id=seg_id, metric="occupancy", value=occ, timestamp=ts),
                        Telemetry(segment_id=seg_id, metric="electricity", value=elec, timestamp=ts),
                        Telemetry(segment_id=seg_id, metric="network_latency", value=lat, timestamp=ts),
                    ])
            db.add_all(baseline)
            db.commit()
    finally:
        db.close()

    asyncio.create_task(telemetry.start_simulation())
