import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1 import demo_sessions, health, records, slack_operator, workflows
from app.config import settings
from app.domain.exceptions import DomainError

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(DomainError)
async def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            },
            "request_id": f"req_{uuid.uuid4().hex[:8]}",
        },
    )


app.include_router(health.router, prefix="/api/v1")
app.include_router(demo_sessions.router, prefix="/api/v1")
app.include_router(workflows.router, prefix="/api/v1")
app.include_router(records.router, prefix="/api/v1")
app.include_router(slack_operator.router, prefix="/api/v1")

def resolve_static_path(root: Path, requested_path: str) -> Path:
    root = root.resolve()
    try:
        candidate = (root / requested_path).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="File not found") from exc
    if not candidate.is_relative_to(root):
        raise HTTPException(status_code=404, detail="File not found")
    return candidate


# Serve built React SPA when packaged in the Cloud Run container
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
if STATIC_DIR.exists() and (STATIC_DIR / "index.html").exists():
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str) -> FileResponse:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        candidate = resolve_static_path(STATIC_DIR, full_path)
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(resolve_static_path(STATIC_DIR, "index.html")))
