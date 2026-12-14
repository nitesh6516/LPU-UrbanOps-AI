# FastAPI router for campus segments

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.campus import CampusSegment

router = APIRouter(prefix="/api/campus", tags=["campus"])

@router.get("/segments")
def list_segments(db: Session = Depends(get_db)):
    """Return all campus segments."""
    return db.query(CampusSegment).all()

@router.get("/segments/{segment_id}")
def get_segment(segment_id: int, db: Session = Depends(get_db)):
    """Return a single campus segment by ID."""
    seg = db.query(CampusSegment).filter(CampusSegment.id == segment_id).first()
    if not seg:
        raise HTTPException(status_code=404, detail="Segment not found")
    return seg
