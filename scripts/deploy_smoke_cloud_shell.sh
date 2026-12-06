#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-taskweave-voiceops}"
REGION="${REGION:-asia-south1}"
AR_REPO="${AR_REPO:-taskweave}"
SERVICE="taskweave-voiceops-smoke"
RUNTIME_SA="${RUNTIME_SA:-taskweave-runtime@${PROJECT_ID}.iam.gserviceaccount.com}"
SLACK_MODE="${SLACK_MODE:-simulated}"
slack_flags=()
case "$SLACK_MODE" in
  simulated) ;;
  live)
    if ! [[ "${SLACK_WEBHOOK_VERSION:-}" =~ ^[1-9][0-9]*$ &&
            "${SLACK_OPERATOR_VERSION:-}" =~ ^[1-9][0-9]*$ ]]; then
      echo "Live Slack requires explicit numeric SLACK_WEBHOOK_VERSION and SLACK_OPERATOR_VERSION." >&2
      exit 1
    fi
    slack_flags=(--update-secrets="SLACK_WEBHOOK_URL=taskweave-slack-webhook:${SLACK_WEBHOOK_VERSION},SLACK_OPERATOR_TOKEN=taskweave-slack-operator:${SLACK_OPERATOR_VERSION}")
    ;;
  *) echo "SLACK_MODE must be simulated or live." >&2; exit 1 ;;
esac

cd "$(git rev-parse --show-toplevel)"
working_tree="$(git status --porcelain --untracked-files=all)"
if [[ -n "$working_tree" ]]; then
  echo "Release builds require a clean working tree. Review and commit the candidate first." >&2
  exit 1
fi
commit="$(git rev-parse HEAD)"
tag="${commit:0:12}-$(date -u +%Y%m%d%H%M%S)-$(openssl rand -hex 6)"
repository="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${SERVICE}"
tagged_image="${repository}:${tag}"

check_policy() {
  local scope="$1" policy="$2"
  if ! jq -e '
    type == "object" and
    ([.bindings[]?.members[]? | select(. == "allUsers" or . == "allAuthenticatedUsers")] | length == 0)
  ' <<<"$policy" >/dev/null; then
    echo "Cannot verify restricted IAM at ${scope}. Resolve public bindings or unreadable policy." >&2
    exit 1
  fi
}

check_ancestry() {
  local ancestors entries type id policy
  ancestors="$(gcloud projects get-ancestors "$PROJECT_ID" --format=json)"
  entries="$(jq -er '
    if type == "array" and any(.[]; .type == "project")
    then .[] | [.type, .id] | @tsv
    else error("Could not verify project ancestry")
    end
  ' <<<"$ancestors")"
  while IFS=$'\t' read -r type id; do
    case "$type" in
      project) policy="$(gcloud projects get-iam-policy "$id" --format=json)" ;;
      folder) policy="$(gcloud resource-manager folders get-iam-policy "$id" --format=json)" ;;
      organization) policy="$(gcloud organizations get-iam-policy "$id" --format=json)" ;;
      *) echo "Unexpected IAM ancestor type: ${type}" >&2; exit 1 ;;
    esac
    check_policy "${type}/${id}" "$policy"
  done <<<"$entries"
}

check_service() {
  local policy config
  policy="$(gcloud run services get-iam-policy "$SERVICE" --project="$PROJECT_ID" --region="$REGION" --format=json)"
  check_policy "$SERVICE" "$policy"
  config="$(gcloud run services describe "$SERVICE" --project="$PROJECT_ID" --region="$REGION" --format=json)"
  jq -e '
    (.metadata.annotations["run.googleapis.com/invoker-iam-disabled"] // "false") != "true"
    and (.invokerIamDisabled // false) == false
  ' <<<"$config" >/dev/null
}

# Fail closed when the deployer cannot inspect inherited or existing service IAM.
check_ancestry
existing="$(gcloud run services list --project="$PROJECT_ID" --region="$REGION" --format='value(metadata.name)')"
if grep -Fxq "$SERVICE" <<<"$existing"; then
  check_service
fi
gcloud iam service-accounts describe "$RUNTIME_SA" --project="$PROJECT_ID" --format='value(email)' >/dev/null
gcloud artifacts repositories describe "$AR_REPO" --project="$PROJECT_ID" --location="$REGION" --format='value(name)' >/dev/null

# Upload exactly the committed source. The Docker context excludes local build artifacts.
source_dir="$(mktemp -d)"
trap 'rm -rf -- "$source_dir"' EXIT
git archive "$commit" | tar -x -C "$source_dir"
build_id="$(gcloud builds submit "$source_dir" --project="$PROJECT_ID" --region=global --async \
  --config="$source_dir/cloudbuild.yaml" --format='value(id)' \
  --substitutions="_REGION=${REGION},_AR_REPO=${AR_REPO},_SERVICE=${SERVICE},_TAG=${tag}")"
test -n "$build_id"
gcloud builds log "$build_id" --stream --project="$PROJECT_ID" --region=global
build="$(gcloud builds describe "$build_id" --project="$PROJECT_ID" --region=global --format=json)"
digest="$(jq -er --arg image "$tagged_image" '
  select(.status == "SUCCESS") | .results.images[] | select(.name == $image) | .digest
' <<<"$build")"
if [[ ! "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  echo "Could not verify the release image digest." >&2
  exit 1
fi
image="${repository}@${digest}"
printf 'Git commit: %s\nCloud Build ID: %s\nImage: %s\n' "$commit" "$build_id" "$image"

gcloud run deploy "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
  --image="$image" --service-account="$RUNTIME_SA" \
  --invoker-iam-check --no-allow-unauthenticated \
  --min=0 --min-instances=0 --max=1 \
  --memory=1Gi --cpu=1 --concurrency=20 --timeout=90 \
  "${slack_flags[@]}" \
  --set-env-vars="ENVIRONMENT=production,STORAGE_BACKEND=firestore,GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=global,GEMINI_MODEL=gemini-3.5-flash-lite,SLACK_MODE=${SLACK_MODE}"

check_ancestry
check_service
url="$(gcloud run services describe "$SERVICE" --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)')"
anonymous_status="$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' "${url}/api/v1/health")"
if [[ "$anonymous_status" != 401 && "$anonymous_status" != 403 ]]; then
  echo "Anonymous access verification failed with HTTP ${anonymous_status}." >&2
  exit 1
fi
printf 'Restricted smoke URL: %s\nAnonymous health status: %s\n' "$url" "$anonymous_status"
