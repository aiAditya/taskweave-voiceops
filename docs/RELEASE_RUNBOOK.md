# Cloud Run release runbook

## Restricted smoke service

Use Cloud Shell in the target project from a clean checkout of the approved candidate. Use synthetic input only. The script preflights service and inherited IAM and conservatively rejects any `allUsers` or `allAuthenticatedUsers` binding in those policies, including bindings to unrelated roles. Inability to inspect an ancestor fails the preflight. Organization-level IAM, group membership, custom roles, and conditions require review by the project administrator.

Use the existing dedicated runtime service account. Verify its effective permissions are limited to the Firestore data operations and Vertex AI invocation the service needs (typically Firestore User and Vertex AI User, scoped to the existing project and database where supported). The deployer needs permission to inspect IAM, submit Cloud Build, use the Artifact Registry repository, deploy Cloud Run, and act as the runtime account. The tester needs Cloud Run Invoker on the smoke service or through a narrowly scoped inherited grant. Grant a specific user or approved tester group through existing IAM administration. The deployment script creates no IAM bindings for testers.

```bash
export PROJECT_ID=taskweave-voiceops
export REGION=asia-south1
export AR_REPO=taskweave
export SERVICE=taskweave-voiceops-smoke
bash scripts/deploy_smoke_cloud_shell.sh
```

Save the printed Git commit and digest in the release record. The build uploads a Git archive of that commit and deploys the resulting digest with zero minimum and one maximum instance. The script verifies IAM again and checks that an anonymous health request is denied. It leaves the existing public service and traffic alone.

The allowance counts planning requests: text, voice, and clarification each reserve one slot before ADK runs. A reservation counts even when the upstream request fails. One ADK run may make multiple Gemini calls, so the allowance does not meter individual Vertex AI calls. The separate process-local limiter uses the transport peer and may group clients behind the Cloud Run proxy. Limits are neither distributed across instances nor a project-wide spend cap. Reset issues a new session token and allowance. Old sessions keep their original expiration and remain stored until an administrator arranges cleanup.

## Authenticated browser

Start the authenticated Cloud Run proxy from an authorized workstation. Open its local URL in a browser with microphone access.

```bash
gcloud run services proxy "$SERVICE" --project "$PROJECT_ID" --region "$REGION" --port 8080
```

Open `http://localhost:8080`. Record a synthetic report for an explicit seeded order and quantity. Verify the recognized details before checking the confirmation box, and confirm one set of records appears after approval. Check that the plan cannot be approved before voice confirmation. Replan a workflow, check that it displays the new revision, then reset while a model request is pending and confirm the new dashboard remains empty.

## Authenticated API

Use an approved tester identity. Avoid shell tracing and keep the session token out of shared logs.

```bash
SMOKE_URL="$(gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)')"
api() {
  curl --fail-with-body --silent --show-error \
    -H "Authorization: Bearer $(gcloud auth print-identity-token)" "$@"
}

api "$SMOKE_URL/api/v1/health"
SID="$(api -X POST "$SMOKE_URL/api/v1/demo-sessions" | jq -er .session_id)"
PLAN="$(api -X POST "$SMOKE_URL/api/v1/workflows/text" \
  -H "X-Demo-Session-Id: $SID" -H 'Content-Type: application/json' \
  -d '{"instruction":"ORD-1045 delivered 15 boxes in good condition."}')"
jq -e '.status == "AWAITING_APPROVAL" and .validation_result.valid and .proposed_plan.delivery_record.order_code == "ORD-1045" and .proposed_plan.delivery_record.delivered_quantity == 15' <<<"$PLAN"
WF="$(jq -er .workflow_id <<<"$PLAN")"
BODY="$(jq -c --arg key "$(openssl rand -hex 16)" \
  '{idempotency_key: $key, expected_plan_version: .plan_version, expected_plan_hash: .plan_hash}' <<<"$PLAN")"
approve() {
  api -X POST "$SMOKE_URL/api/v1/workflows/$WF/approve" \
    -H "X-Demo-Session-Id: $SID" -H 'Content-Type: application/json' -d "$BODY"
}

OUT="$(mktemp -d)"
approve >"$OUT/first.json" & FIRST_PID=$!
approve >"$OUT/second.json" & SECOND_PID=$!
wait "$FIRST_PID"
wait "$SECOND_PID"
jq -es 'map(.idempotent_replay) | sort == [false,true]' "$OUT/first.json" "$OUT/second.json"
jq -es '.[0].created_records == .[1].created_records' "$OUT/first.json" "$OUT/second.json"
api "$SMOKE_URL/api/v1/records/deliveries" -H "X-Demo-Session-Id: $SID" | jq -e 'length == 1'

NEW_SID="$(api -X POST "$SMOKE_URL/api/v1/demo-sessions/reset" -H "X-Demo-Session-Id: $SID" | jq -er .session_id)"
test "$NEW_SID" != "$SID"
api "$SMOKE_URL/api/v1/records/deliveries" -H "X-Demo-Session-Id: $NEW_SID" | jq -e 'length == 0'
api "$SMOKE_URL/api/v1/records/deliveries" -H "X-Demo-Session-Id: $SID" | jq -e 'length == 1'
```

Repeat in fresh sessions with different keys on the same workflow and with one approval and one rejection. Expect one successful operation and one conflict in each case. Repeat the raw 50-versus-10 report and check it cannot be approved. Investigate unexpected results against the smoke service logs before considering promotion.

## Production promotion and rollback

Use this separate procedure only after authorization and smoke verification. Record the current named revision weights before staging. Use the digest from the smoke release record exactly as printed. This procedure preserves the existing service IAM and environment by avoiding changes to those settings. Compare them with the smoke environment before moving traffic.

```bash
PROD=taskweave-voiceops
TESTED_IMAGE='REGISTRY/PROJECT/REPOSITORY/taskweave-voiceops-smoke@sha256:TESTED_DIGEST'
STATE="production-before-$(date -u +%Y%m%d%H%M%S).json"
gcloud run services describe "$PROD" --project "$PROJECT_ID" --region "$REGION" --format='json(status.traffic)' > "$STATE"
ROLLBACK="$(jq -er '[.status.traffic[] | select(.percent > 0) | "\(.revisionName)=\(.percent)"] | select(length > 0) | join(",")' "$STATE")"
printf 'Rollback allocation: %s\n' "$ROLLBACK"

SUFFIX="r-$(date -u +%Y%m%d%H%M%S)"
REVISION="$PROD-$SUFFIX"
gcloud run deploy "$PROD" --project "$PROJECT_ID" --region "$REGION" \
  --image "$TESTED_IMAGE" --revision-suffix "$SUFFIX" --no-traffic
gcloud run revisions describe "$REVISION" --project "$PROJECT_ID" --region "$REGION" --format=json |
  jq -e --arg image "$TESTED_IMAGE" '.spec.containers[0].image == $image and any(.status.conditions[]; .type == "Ready" and .status == "True")'
```

The following command moves public traffic and is a separate explicit release decision.

```bash
gcloud run services update-traffic "$PROD" --project "$PROJECT_ID" --region "$REGION" --to-revisions "$REVISION=100"
```

Restore the captured traffic allocation if verification fails. Traffic rollback does not undo Firestore writes.

```bash
gcloud run services update-traffic "$PROD" --project "$PROJECT_ID" --region "$REGION" --to-revisions "$ROLLBACK"
gcloud run services describe "$PROD" --project "$PROJECT_ID" --region "$REGION" --format='yaml(status.traffic)'
```
