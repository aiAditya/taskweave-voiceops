


# Live Slack on the restricted demo

Live mode is available only on the IAM-restricted Cloud Run service `taskweave-voiceops-smoke`. An operator credential is required to dispatch. The webhook remains server-side. For browser dispatch, connect in **Integrations** using the operator credential. The form clears the credential and the
server issues a 15-minute secure browser session scoped to the current demo session. Use **Disconnect** on a shared
browser. Selecting Slack in a draft stores a simulated alert by default. In live mode approval commits a pending notification and a durable job. An authorized dispatch request sends that single job after commit.

## Slack app

1. At [Slack Apps](https://api.slack.com/apps), choose **Create New App**, **From scratch**, and select the demo workspace. Use a dedicated synthetic-data channel.
2. Open **Incoming Webhooks** and enable **Activate Incoming Webhooks**. Choose **Add New Webhook to Workspace**, select the demo channel, and authorize the app. Workspace approval or private channel access may be required.
3. Copy the generated URL directly into the hidden Secret Manager prompt below. The Slack channel is fixed by Slack when the webhook is authorized. The approved recipient in the message is business context.

## Secret Manager and per-secret IAM

Run in Cloud Shell with project administration access. Disable shell tracing before entering or generating credentials.

```bash
set +x
export PROJECT_ID=taskweave-voiceops
export REGION=asia-south1
export SERVICE=taskweave-voiceops-smoke
export RUNTIME_SA="taskweave-runtime@$PROJECT_ID.iam.gserviceaccount.com"

gcloud services enable secretmanager.googleapis.com --project "$PROJECT_ID"
for secret in taskweave-slack-webhook taskweave-slack-operator; do
  if ! gcloud secrets describe "$secret" --project "$PROJECT_ID" >/dev/null 2>&1; then
    gcloud secrets create "$secret" --replication-policy=automatic --project "$PROJECT_ID"
  fi
  gcloud secrets add-iam-policy-binding "$secret" --project "$PROJECT_ID" \
    --member="serviceAccount:$RUNTIME_SA" --role="roles/secretmanager.secretAccessor"
done

read -rsp 'Slack Incoming Webhook URL: ' WEBHOOK
printf '\n'
WEBHOOK_REF="$(printf '%s' "$WEBHOOK" | gcloud secrets versions add taskweave-slack-webhook \
  --data-file=- --project "$PROJECT_ID" --format='value(name)')"
unset WEBHOOK

SLACK_OPERATOR_TOKEN="$(openssl rand -hex 32)"
OPERATOR_REF="$(printf '%s' "$SLACK_OPERATOR_TOKEN" | gcloud secrets versions add taskweave-slack-operator \
  --data-file=- --project "$PROJECT_ID" --format='value(name)')"
export SLACK_WEBHOOK_VERSION="${WEBHOOK_REF##*/}"
export SLACK_OPERATOR_VERSION="${OPERATOR_REF##*/}"
```

Keep the operator token in the current shell session or a team-approved secret store. An operator lacking the token may obtain it only through a separately authorized secure channel or a narrowly scoped Secret Manager role on the operator secret. Do not give testers access to the webhook secret. Do not place either value in Git, shell history, browser storage, or shared logs. Use a named and already trusted tester identity with Cloud Run Invoker permission.

## Restricted deployment

After review and a clean committed checkout, run the existing smoke deployment script with explicit secret versions:

```bash
SLACK_MODE=live bash scripts/deploy_smoke_cloud_shell.sh
```

The script configures secret-backed environment variables, enforces restricted smoke IAM and checks that an anonymous health request is denied. Keep the production service in simulated mode. Run the script without `SLACK_MODE=live` to disable live dispatch on a subsequent smoke deployment.

In the restricted live service, new mandatory manager escalations default to Slack when
the report leaves the channel unspecified. An explicit in-app, email, or Slack request
takes precedence. The review screen shows the channel before approval. Existing approved
in-app alerts keep their original channel.

## Browser dispatch

On the authenticated smoke service, approve a plan with a Slack notification, then open **Integrations**. Connect
operator access once and choose **Send to Slack** beside the pending notification. Check the status and attempt count against one message in the configured channel. A failed authorization leaves the outbox untouched. Use **Refresh status** after checking Slack when a result is uncertain.

## Real Slack verification

Use a fresh synthetic session. Run one block at a time and stop if any check fails. Inspect the plan before approval. These commands add an approved Slack notification for the authoritative eligible manager; the webhook destination is still the configured Slack channel.

```bash
set +x
SMOKE_URL="$(gcloud run services describe "$SERVICE" --project "$PROJECT_ID" \
  --region "$REGION" --format='value(status.url)')"
api() {
  curl --fail-with-body --silent --show-error \
    -H "Authorization: Bearer $(gcloud auth print-identity-token)" "$@"
}
SID="$(api -X POST "$SMOKE_URL/api/v1/demo-sessions" | jq -er .session_id)"
REF="$(api "$SMOKE_URL/api/v1/records/reference" -H "X-Demo-Session-Id: $SID")"
MANAGER="$(jq -er '[.team_members[] | select(.role == "MANAGER")][0].member_id' <<<"$REF")"
PLAN="$(api -X POST "$SMOKE_URL/api/v1/workflows/text" -H "X-Demo-Session-Id: $SID" \
  -H 'Content-Type: application/json' \
  -d '{"instruction":"ORD-1045 delivered 15 boxes in good condition."}')"
jq -e '.status == "AWAITING_APPROVAL" and .validation_result.valid
  and .proposed_plan.delivery_record.order_code == "ORD-1045"
  and .proposed_plan.delivery_record.delivered_quantity == 15' <<<"$PLAN"
WF="$(jq -er .workflow_id <<<"$PLAN")"
BODY="$(jq -c --arg key "$(openssl rand -hex 16)" --arg manager "$MANAGER" '
  {idempotency_key: $key, expected_plan_version: .plan_version, expected_plan_hash: .plan_hash,
   approved_plan: (.proposed_plan | .notifications = [{
     recipient_id: $manager, channel: "SLACK_SIMULATED", severity: "INFO",
     subject: "Verify ORD-1045 receipt", message: "Confirm this synthetic demo delivery in the approved records."
   }])
  }' <<<"$PLAN")"
approve() {
  api -X POST "$SMOKE_URL/api/v1/workflows/$WF/approve" \
    -H "X-Demo-Session-Id: $SID" -H 'Content-Type: application/json' -d "$BODY"
}
jq '{transcript, proposed_plan, validation_result}' <<<"$PLAN"
read -rp 'Inspect the plan above. Type APPROVE to continue: ' decision
test "$decision" = APPROVE
RESULT="$(approve)"
NOTICE="$(jq -er '.created_records.notification_ids[0]' <<<"$RESULT")"
approve | jq -e '.idempotent_replay == true'
api "$SMOKE_URL/api/v1/records/notifications" -H "X-Demo-Session-Id: $SID" |
  jq -e --arg id "$NOTICE" '.[] | select(.notification_id == $id and .channel == "SLACK" and .status == "PENDING")'

DISPATCH_URL="$SMOKE_URL/api/v1/workflows/$WF/notifications/$NOTICE/dispatch"
curl --silent --show-error -o /dev/null -w 'Expected denial: HTTP %{http_code}\n' \
  -X POST -H "Authorization: Bearer $(gcloud auth print-identity-token)" \
  -H "X-Demo-Session-Id: $SID" "$DISPATCH_URL"
dispatch() {
  printf 'header = "X-Slack-Operator-Token: %s"\n' "$SLACK_OPERATOR_TOKEN" |
    api --config - -X POST -H "X-Demo-Session-Id: $SID" "$DISPATCH_URL"
}
dispatch | jq -e '.status == "SENT" and .attempts == 1'
dispatch | jq -e '.status == "SENT" and .attempts == 1'
api "$SMOKE_URL/api/v1/records/deliveries" -H "X-Demo-Session-Id: $SID" | jq -e 'length == 1'
unset SLACK_OPERATOR_TOKEN
```

Verify a single message in the dedicated Slack channel with the workflow and notification IDs and the synthetic-data label. The dashboard **Refresh delivery status** button reloads the current state. A rate limit (HTTP 429) keeps the job pending until `next_attempt_at`, up to three attempts total. Reissue the authenticated dispatch only after that timestamp. A transport error, ambiguous response, or abandoned dispatch becomes **UNKNOWN**. Reconcile using the workflow and notification IDs in Slack. Unknown jobs cannot be resent through this endpoint. Committed records remain in Firestore even when Slack delivery fails.
