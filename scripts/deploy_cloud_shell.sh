#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-taskweave-voiceops}"
REGION="${REGION:-asia-south1}"
AR_REPO="${AR_REPO:-taskweave}"
SERVICE_NAME="${SERVICE_NAME:-taskweave-voiceops}"
RUNTIME_SA="${RUNTIME_SA:-taskweave-runtime@taskweave-voiceops.iam.gserviceaccount.com}"
VERTEX_LOCATION="${VERTEX_LOCATION:-global}"
GEMINI_MODEL="${GEMINI_MODEL:-gemini-3.5-flash-lite}"
IMAGE_TAG="${IMAGE_TAG:-$(git rev-parse --short HEAD 2>/dev/null || echo latest)}"
IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${SERVICE_NAME}:${IMAGE_TAG}"

echo "==> Setting active GCP project: ${PROJECT_ID}"
gcloud config set project "${PROJECT_ID}"

echo "==> Ensuring Artifact Registry repository '${AR_REPO}' exists in ${REGION}"
if ! gcloud artifacts repositories describe "${AR_REPO}" --location="${REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format=docker \
    --location="${REGION}" \
    --description="TaskWeave VoiceOps container images"
fi

echo "==> Building and pushing image via Cloud Build: ${IMAGE_URI}"
gcloud builds submit \
  --config=cloudbuild.yaml \
  --substitutions="_REGION=${REGION},_AR_REPO=${AR_REPO},_SERVICE=${SERVICE_NAME},_TAG=${IMAGE_TAG}" \
  .

echo "==> Deploying to Cloud Run (${REGION}) with runtime service account ${RUNTIME_SA}"
gcloud run deploy "${SERVICE_NAME}" \
  --image="${IMAGE_URI}" \
  --region="${REGION}" \
  --platform=managed \
  --service-account="${RUNTIME_SA}" \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=3 \
  --memory=1Gi \
  --cpu=1 \
  --concurrency=20 \
  --timeout=90 \
  --set-env-vars="ENVIRONMENT=production,STORAGE_BACKEND=firestore,GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${VERTEX_LOCATION},GEMINI_MODEL=${GEMINI_MODEL}"

SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" --region="${REGION}" --format='value(status.url)')"
echo "==> Deployment complete!"
echo "    Service URL: ${SERVICE_URL}"
echo "    Health Check: ${SERVICE_URL}/api/v1/health"
