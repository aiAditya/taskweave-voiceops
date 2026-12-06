# Stage 1: Build React + Vite frontend
FROM node:22-slim AS frontend-builder
WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Python 3.12 FastAPI + Google ADK runtime
FROM python:3.12-slim
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

COPY backend/pyproject.toml ./
RUN pip install --no-cache-dir .

COPY backend/app ./app
COPY --from=frontend-builder /frontend/dist ./static

EXPOSE 8080
CMD ["sh", "-c", "uvicorn app.main:app --no-proxy-headers --host 0.0.0.0 --port ${PORT:-8080}"]
