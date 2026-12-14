"""Database utilities for FastAPI backend.

Creates a SQLite engine, a session local scoped to each request, and the declarative base.
"""

import os
# Disable SQLAlchemy C extensions to avoid DLL issues on restrictive systems
os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./lpu_urbanops_ai.db")

# SQLite needs connect_args for thread safety
engine = create_engine(
    DATABASE_URL, connect_args={"check_same_thread": False}
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

def get_db():
    """FastAPI dependency that provides a database session and closes it after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
