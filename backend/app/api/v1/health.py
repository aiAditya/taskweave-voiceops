from fastapi import APIRouter

from app.config import settings

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check() -> dict:
    return {
        "status": "ok",
        "service": "taskweave-voiceops",
        "storage_backend": settings.storage_backend,
        "vertex_ai_enabled": settings.google_genai_use_vertexai,
        "gemini_model": settings.gemini_model,
    }
