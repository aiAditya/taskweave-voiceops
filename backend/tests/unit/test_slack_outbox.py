import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest
from pydantic import SecretStr

from app.config import settings
from app.domain.models import NotificationChannel, OutboxStatus
from app.main import app
from app.modules.execution import service as execution
from app.modules.notifications import slack
from tests.unit.test_validation_regression import _make_plan, _setup_client

# These are fake placeholders. Tests replace the provider or the HTTPS connection.
OPERATOR = "fixture-operator-token-" + "z" * 24
WEBHOOK = "https://hooks.slack.com/services/TEST/DEMO/fake-placeholder"


@pytest.fixture
def slack_settings(monkeypatch):
    monkeypatch.setenv("K_SERVICE", "taskweave-voiceops-smoke")
    monkeypatch.setattr(settings, "slack_mode", "live")
    monkeypatch.setattr(settings, "slack_webhook_url", SecretStr(WEBHOOK))
    monkeypatch.setattr(settings, "slack_operator_token", SecretStr(OPERATOR))


def start_slack_workflow():
    def planner(_sid, report):
        plan = _make_plan(transcript=report)
        plan.notifications[0].channel = NotificationChannel.SLACK_SIMULATED
        return plan

    client, repo = _setup_client(planner)
    sid = client.post("/api/v1/demo-sessions").json()["session_id"]
    headers = {"X-Demo-Session-Id": sid}
    workflow = client.post("/api/v1/workflows/text", headers=headers,
                           json={"instruction": "ORD-1042 delivered 8 pallets, 2 damaged. Notify Sarah via Slack."}).json()
    assert workflow["status"] == "AWAITING_APPROVAL"
    path = f"/api/v1/workflows/{workflow['workflow_id']}"
    body = {
        "idempotency_key": "slack-test-approval",
        "expected_plan_version": workflow["plan_version"],
        "expected_plan_hash": workflow["plan_hash"],
    }
    return client, repo, sid, headers, workflow, path, body


def install_provider(monkeypatch, send):
    class FakeProvider:
        def __init__(self, _url):
            pass

        def send(self, message):
            return send(message)

    monkeypatch.setattr(execution, "SlackWebhookProvider", FakeProvider)


def test_approval_enqueues_once_and_only_operator_can_dispatch(slack_settings, monkeypatch):
    posted = []
    install_provider(monkeypatch, lambda message: posted.append(message) or slack.DeliveryOutcome(OutboxStatus.SENT))
    client, repo, sid, headers, workflow, path, body = start_slack_workflow()
    operator_headers = {**headers, "X-Slack-Operator-Token": OPERATOR}
    try:
        early = client.post(f"{path}/notifications/notif_{'0' * 24}/dispatch", headers=operator_headers)
        assert early.status_code == 404
        assert posted == []
        first = client.post(f"{path}/approve", headers=headers, json=body)
        assert first.status_code == 200
        result = first.json()
        assert result["approval_ms"] >= 0
        replay = client.post(f"{path}/approve", headers=headers, json=body).json()
        assert replay["idempotent_replay"] is True
        assert replay["created_records"] == result["created_records"]
        record = repo.list_notifications(sid)[0]
        assert result["created_records"]["notification_ids"] == [record.notification_id]
        assert record.channel == "SLACK" and record.status == "PENDING"
        assert record.dispatch_attempts == 0
        assert posted == []

        route = f"{path}/notifications/{record.notification_id}/dispatch"
        assert client.post(route, headers=headers).status_code == 403
        assert client.post(route, headers={**headers, "X-Slack-Operator-Token": "invalid"}).status_code == 403
        other = client.post("/api/v1/demo-sessions").json()["session_id"]
        assert client.post(route, headers={**operator_headers, "X-Demo-Session-Id": other}).status_code == 404
        sent = client.post(route, headers=operator_headers)
        assert sent.status_code == 200
        assert sent.json()["status"] == "SENT"
        assert sent.json()["attempts"] == 1
        assert WEBHOOK not in sent.text and OPERATOR not in sent.text
        assert client.post(route, headers=operator_headers).json() == sent.json()
        assert len(posted) == 1
        for expected in [
            "SYNTHETIC DEMO DATA", "ORD-1042", "Acme Logistics Corp", "Delivered: 8 pallets",
            "Shortage: 2 pallets", "Condition: DAMAGED", "Priority: HIGH",
            "Assigned manager: Sarah", "Required action:", workflow["workflow_id"], record.notification_id,
        ]:
            assert expected in posted[0]
        assert len(repo.list_deliveries(sid)) == len(repo.list_audit_logs(sid)) == 1
        delivered = repo.list_notifications(sid)[0]
        assert delivered.status == "SENT"
        assert delivered.dispatch_attempts == 1
        assert delivered.delivery_updated_at is not None
        assert delivered.sending_since is None
    finally:
        app.dependency_overrides.clear()


def test_public_service_fails_closed_even_with_live_settings(slack_settings, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "taskweave-voiceops")
    install_provider(monkeypatch, lambda *_: pytest.fail("Public service attempted Slack dispatch"))
    client, repo, sid, headers, _workflow, path, body = start_slack_workflow()
    try:
        assert client.post(f"{path}/approve", headers=headers, json=body).status_code == 200
        record = repo.list_notifications(sid)[0]
        assert record.channel == NotificationChannel.SLACK_SIMULATED
        assert record.status == "SENT_SIMULATED"
        denied = client.post(f"{path}/notifications/{record.notification_id}/dispatch",
                             headers={**headers, "X-Slack-Operator-Token": OPERATOR})
        assert denied.status_code == 404
        assert denied.json()["error"]["code"] == "SLACK_DISABLED"
    finally:
        app.dependency_overrides.clear()


def test_concurrent_dispatch_uses_one_claim(slack_settings, monkeypatch):
    sending, resume = Event(), Event()
    calls = []

    def send(message):
        calls.append(message)
        sending.set()
        assert resume.wait(5)
        return slack.DeliveryOutcome(OutboxStatus.SENT)

    install_provider(monkeypatch, send)
    client, repo, sid, headers, workflow, path, body = start_slack_workflow()
    try:
        assert client.post(f"{path}/approve", headers=headers, json=body).status_code == 200
        notice = repo.list_notifications(sid)[0]
        service = execution.ExecutionService(repo)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(service.dispatch_slack, sid, workflow["workflow_id"], notice.notification_id)
            try:
                assert sending.wait(5)
                pending = service.dispatch_slack(sid, workflow["workflow_id"], notice.notification_id)
                assert pending.status == OutboxStatus.PENDING
                assert pending.attempts == 1
                assert repo.list_notifications(sid)[0].sending_since is not None
            finally:
                resume.set()
            assert first.result(5).status == OutboxStatus.SENT
        assert len(calls) == 1
    finally:
        app.dependency_overrides.clear()


def test_unknown_and_expired_claims_are_never_resent(slack_settings, monkeypatch):
    calls = []

    def send(message):
        calls.append(message)
        raise TimeoutError("fixture with confidential transport detail")

    install_provider(monkeypatch, send)
    client, repo, sid, headers, workflow, path, body = start_slack_workflow()
    try:
        assert client.post(f"{path}/approve", headers=headers, json=body).status_code == 200
        notice = repo.list_notifications(sid)[0]
        route = f"{path}/notifications/{notice.notification_id}/dispatch"
        authorized = {**headers, "X-Slack-Operator-Token": OPERATOR}
        first = client.post(route, headers=authorized)
        assert first.json()["status"] == "UNKNOWN"
        assert "confidential" not in first.text
        assert client.post(route, headers=authorized).json() == first.json()
        assert len(calls) == 1
        assert repo.list_deliveries(sid) and repo.list_audit_logs(sid)

        # Simulate a worker that committed a claim and then lost its response.
        repo.update_slack_job(sid, workflow["workflow_id"], notice.notification_id, lambda job: job.model_copy(update={
            "status": OutboxStatus.PENDING, "claim_id": "abandoned",
            "claimed_at": datetime.now(timezone.utc) - timedelta(seconds=50),
        }))
        expired = client.post(route, headers=authorized).json()
        assert expired["status"] == "UNKNOWN"
        assert expired["error_code"] == "DISPATCH_LEASE_EXPIRED"
        assert len(calls) == 1
        assert repo.list_notifications(sid)[0].status == "UNKNOWN"
    finally:
        app.dependency_overrides.clear()


def test_only_declined_delivery_can_retry_with_backoff_and_cap(slack_settings, monkeypatch):
    now = datetime.now(timezone.utc)
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, _tz):
            return now

    def rate_limited(message):
        calls.append(message)
        return slack.DeliveryOutcome(OutboxStatus.PENDING, "SLACK_RATE_LIMITED", 30)

    install_provider(monkeypatch, rate_limited)
    monkeypatch.setattr(execution, "datetime", Clock)
    client, repo, sid, headers, workflow, path, body = start_slack_workflow()
    try:
        assert client.post(f"{path}/approve", headers=headers, json=body).status_code == 200
        notice = repo.list_notifications(sid)[0]
        service = execution.ExecutionService(repo)
        for attempt in (1, 2, 3):
            result = service.dispatch_slack(sid, workflow["workflow_id"], notice.notification_id)
            assert result.attempts == attempt
            if attempt < 3:
                assert result.status == OutboxStatus.PENDING
                assert result.next_attempt_at == now + timedelta(seconds=30)
                assert service.dispatch_slack(sid, workflow["workflow_id"], notice.notification_id) == result
                assert len(calls) == attempt
                now += timedelta(seconds=30)
            else:
                assert result.status == OutboxStatus.FAILED
        assert len(calls) == 3
        assert repo.list_notifications(sid)[0].status == "FAILED"
        assert repo.list_deliveries(sid) and repo.list_audit_logs(sid)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(("code", "expected"), [
    (200, OutboxStatus.SENT), (429, OutboxStatus.PENDING), (403, OutboxStatus.FAILED),
    (500, OutboxStatus.UNKNOWN), (408, OutboxStatus.UNKNOWN), (302, OutboxStatus.UNKNOWN),
])
def test_slack_http_classification_and_no_redirect(code, expected, monkeypatch):
    calls = []

    class Connection:
        def __init__(self, host, timeout):
            assert host == "hooks.slack.com"
            assert timeout == 4

        def request(self, method, path, *, body, headers):
            assert method == "POST"
            assert path.startswith("/services/")
            payload = json.loads(body)
            assert payload["unfurl_links"] is False
            assert payload["blocks"][0]["text"]["type"] == "plain_text"
            calls.append(payload)

        def getresponse(self):
            return type("Response", (), {"status": code, "getheader": lambda _, _header: "60"})()

        def close(self):
            pass

    monkeypatch.setattr(slack.http.client, "HTTPSConnection", Connection)
    result = slack.SlackWebhookProvider(WEBHOOK).send("Synthetic")
    assert result.status == expected
    assert len(calls) == 1
    if code == 429:
        assert result.retry_seconds == 60


@pytest.mark.parametrize("url", [
    "https://hooks.slack.com.example.com/services/a/b/c",
    "https://hooks.slack.com@evil.example/services/a/b/c",
    "http://hooks.slack.com/services/a/b/c",
    "https://hooks.slack.com/services/a/b/c?extra=1",
])
def test_webhook_destination_is_allowlisted_without_leaking_configuration(url):
    with pytest.raises(ValueError, match=r"^Invalid Slack webhook configuration[.]$"):
        slack.SlackWebhookProvider(url)


def test_browser_operator_session_scope_csrf_expiration_and_disconnect(slack_settings, monkeypatch):
    from app.api.v1 import slack_operator

    posted = []
    install_provider(monkeypatch, lambda message: posted.append(message) or slack.DeliveryOutcome(OutboxStatus.SENT))
    client, repo, sid, headers, _, path, body = start_slack_workflow()
    session_route = "https://testserver/api/v1/slack/operator-session"
    try:
        assert client.post(path + "/approve", headers=headers, json=body).status_code == 200
        notification = repo.list_notifications(sid)[0]
        dispatch_url = "https://testserver" + path + f"/notifications/{notification.notification_id}/dispatch"
        assert client.post(session_route, headers=headers).status_code == 403
        authorization = {**headers, "X-Slack-Operator-Token": OPERATOR}
        assert client.post(session_route, headers={**authorization, "Sec-Fetch-Site": "cross-site"}).status_code == 403
        connected = client.post(session_route, headers=authorization)
        assert connected.status_code == 200
        cookie = connected.headers["set-cookie"]
        for attribute in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=900"):
            assert attribute in cookie
        assert OPERATOR not in cookie and OPERATOR not in connected.text
        csrf = connected.json()["csrf_token"]
        assert client.get(session_route, headers=headers).json()["csrf_token"] == csrf
        assert client.get(session_route, headers={**headers, "Sec-Fetch-Site": "same-site"}).status_code == 403
        browser = {**headers, "X-Slack-CSRF": csrf}
        assert client.post(dispatch_url, headers=headers).status_code == 403
        assert client.post(dispatch_url, headers={**browser, "X-Slack-CSRF": "invalid"}).status_code == 403
        assert client.post(dispatch_url, headers={**browser, "Sec-Fetch-Site": "cross-site"}).status_code == 403
        other = client.post("/api/v1/demo-sessions").json()["session_id"]
        assert client.post(dispatch_url, headers={**browser, "X-Demo-Session-Id": other}).status_code == 403
        with monkeypatch.context() as clock:
            from types import SimpleNamespace

            clock.setattr(slack_operator, "time", SimpleNamespace(
                time=lambda: int(datetime.now(timezone.utc).timestamp()) + slack_operator.TTL_SECONDS
            ))
            assert client.post(dispatch_url, headers=browser).status_code == 403
        assert posted == []
        assert client.post(dispatch_url, headers=browser).json()["status"] == "SENT"
        assert client.post(dispatch_url, headers=browser).json()["status"] == "SENT"
        assert len(posted) == 1
        assert client.delete(session_route, headers=headers).status_code == 403
        assert client.delete(session_route, headers=browser).status_code == 200
        assert client.get(session_route, headers=headers).json()["csrf_token"] is None
        assert client.post(dispatch_url, headers=browser).status_code == 403
        monkeypatch.setattr(settings, "slack_mode", "simulated")
        assert client.get(session_route, headers=headers).json() == {"available": False, "csrf_token": None}
        assert client.post(session_route, headers=authorization).status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("scenario", "live", "channel_request", "proposed_channel", "record_channel"),
    [
        ("damaged", True, "", "SLACK_SIMULATED", "SLACK"),
        ("damaged", False, "", "IN_APP_ALERT", "IN_APP_ALERT"),
        ("partial", True, "", "SLACK_SIMULATED", "SLACK"),
        ("temperature", True, "", "SLACK_SIMULATED", "SLACK"),
        ("temperature_existing_alert", True, "", "SLACK_SIMULATED", "SLACK"),
        ("temperature", False, "", "IN_APP_ALERT", "IN_APP_ALERT"),
        ("clean", True, "No temperature warning.", None, None),
        ("damaged", True, "Use an in-app alert.", "IN_APP_ALERT", "IN_APP_ALERT"),
        ("damaged", True, "Notify Sarah by email instead of Slack.", "EMAIL_SIMULATED", "EMAIL_SIMULATED"),
        ("damaged", True, "Do not use Slack.", "IN_APP_ALERT", "IN_APP_ALERT"),
        ("damaged", True, "Notify Sarah via Slack.", "SLACK_SIMULATED", "SLACK"),
        ("damaged", False, "Notify Sarah via Slack.", "SLACK_SIMULATED", "SLACK_SIMULATED"),
    ],
)
def test_escalation_channel_is_reviewable_and_approval_only_queues_live_slack(
    slack_settings, monkeypatch, scenario, live, channel_request, proposed_channel, record_channel,
):
    if not live:
        monkeypatch.setattr(settings, "slack_mode", "simulated")
    posted = []
    install_provider(monkeypatch, lambda message: posted.append(message) or slack.DeliveryOutcome(OutboxStatus.SENT))

    if scenario.startswith("temperature"):
        report = "ORD-1044 delivered 6 thermal containers. One showed a temperature warning."
        order = dict(order_id="ord_1044", order_code="ORD-1044", customer_id="cust_bluewave",
                     customer_name="BlueWave Pharma", expected_quantity=6, delivered_quantity=6,
                     condition="GOOD", with_notification=scenario == "temperature_existing_alert",
                     recipient_id="tm_priya")
    elif scenario == "clean":
        report = "ORD-1042 delivered 10 pallets in good condition."
        order = dict(condition="GOOD", delivered_quantity=10, with_notification=False)
    elif scenario == "partial":
        report = "ORD-1042 delivered 8 pallets in good condition."
        order = dict(condition="GOOD", with_notification=False)
    else:
        report = "ORD-1042 delivered 8 pallets, 2 damaged."
        order = {}

    # A rewritten transcript is not authoritative for typed channel requests.
    client, repo = _setup_client(lambda _sid, _text: _make_plan(transcript=report + " Notify via Slack.", **order))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers,
                               json={"instruction": f"{report} {channel_request}".strip()}).json()
        assert workflow["status"] == "AWAITING_APPROVAL", workflow
        notices = workflow["proposed_plan"]["notifications"]
        assert [notice["channel"] for notice in notices] == ([proposed_channel] if proposed_channel else [])
        assert repo.list_notifications(sid) == []

        path = f"/api/v1/workflows/{workflow['workflow_id']}"
        body = {
            "idempotency_key": "channel-routing-regression",
            "expected_plan_version": workflow["plan_version"],
            "expected_plan_hash": workflow["plan_hash"],
        }
        response = client.post(path + "/approve", headers=headers, json=body)
        assert response.status_code == 200, response.json()
        replay = client.post(path + "/approve", headers=headers, json=body)
        assert replay.json()["idempotent_replay"]
        assert posted == []
        records = client.get("/api/v1/records/notifications", headers=headers).json()
        assert [record["channel"] for record in records] == ([record_channel] if record_channel else [])
        if records:
            record = records[0]
            assert record["status"] == ("PENDING" if record_channel == "SLACK" else "SENT_SIMULATED")
            dispatch = path + f"/notifications/{record['notification_id']}/dispatch"
            if record_channel == "SLACK":
                assert client.post(dispatch, headers=headers).status_code == 403
                response = client.post(dispatch, headers={**headers, "X-Slack-Operator-Token": OPERATOR})
                assert response.json()["status"] == "SENT"
                assert len(posted) == 1
            else:
                response = client.post(dispatch, headers={**headers, "X-Slack-Operator-Token": OPERATOR})
                assert response.status_code == 404
                assert posted == []
    finally:
        app.dependency_overrides.clear()


def test_channel_correction_and_review_override_survive_approval(slack_settings):
    client, repo = _setup_client(lambda _sid, _text: _make_plan(transcript="ORD-1042 delivered 8 pallets. Send via Slack."))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers, json={
            "instruction": "ORD-1042 delivered 8 pallets, 2 damaged. Notify Sarah via Slack.",
        }).json()
        assert workflow["proposed_plan"]["notifications"][0]["channel"] == "SLACK_SIMULATED"
        path = f"/api/v1/workflows/{workflow['workflow_id']}"
        corrected = client.post(path + "/clarify", headers=headers, json={
            "clarification_text": "Use an in-app alert instead of Slack.",
            "expected_plan_version": workflow["plan_version"],
            "expected_plan_hash": workflow["plan_hash"],
        }).json()
        assert corrected["proposed_plan"]["notifications"][0]["channel"] == "IN_APP_ALERT"
        reviewed = corrected["proposed_plan"]
        reviewed["notifications"][0]["channel"] = "EMAIL_SIMULATED"
        result = client.post(path + "/approve", headers=headers, json={
            "approved_plan": reviewed,
            "expected_plan_version": corrected["plan_version"],
            "expected_plan_hash": corrected["plan_hash"],
            "idempotency_key": "channel-review-override",
        })
        assert result.status_code == 200, result.json()
        assert [record.channel for record in repo.list_notifications(sid)] == [NotificationChannel.EMAIL_SIMULATED]
    finally:
        app.dependency_overrides.clear()
