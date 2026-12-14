# FastAPI router for health endpoint (already in main but kept for consistency)

from fastapi import APIRouter

router = APIRouter(tags=["health"])

@router.get("/api/health")
async def health_check():
    return {"status": "ok"}
