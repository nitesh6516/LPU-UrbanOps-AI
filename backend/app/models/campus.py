from sqlalchemy import Column, Integer, String, Boolean
from ..database import Base

class CampusSegment(Base):
    __tablename__ = "campus_segments"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, index=True, nullable=False)
    description = Column(String, nullable=True)
    # Static normal ranges for quick demo (min, max) per metric stored as JSON string
    normal_ranges = Column(String, nullable=True)  # e.g., '{"temperature": [15,30], "occupancy": [0,200]}'
