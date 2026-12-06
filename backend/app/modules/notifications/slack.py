import http.client
import json
import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from app.domain.models import OutboxStatus


@dataclass(frozen=True)
class DeliveryOutcome:
    status: OutboxStatus
    error_code: str | None = None
    retry_seconds: int | None = None


class NotificationProvider(Protocol):
    def send(self, message: str) -> DeliveryOutcome: ...


class SlackWebhookProvider:
    """Posts only to the configured Slack endpoint, with redirects and proxies disabled."""

    def __init__(self, webhook_url: str) -> None:
        try:
            url = urlsplit(webhook_url)
            valid = (
                url.scheme == "https" and url.netloc.lower() in {"hooks.slack.com", "hooks.slack.com:443"}
                and not url.query and not url.fragment
                and re.fullmatch(r"/services/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", url.path)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Invalid Slack webhook configuration.")
        self._path = url.path

    def send(self, message: str) -> DeliveryOutcome:
        body = json.dumps({
            "text": "TaskWeave VoiceOps | Synthetic demo notification",
            "unfurl_links": False,
            "unfurl_media": False,
            "blocks": [{
                "type": "section",
                "text": {"type": "plain_text", "text": message[:2900], "emoji": False},
            }],
        }).encode()
        conn = http.client.HTTPSConnection("hooks.slack.com", timeout=4)
        try:
            conn.request("POST", self._path, body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status == 200:
                return DeliveryOutcome(OutboxStatus.SENT)
            if response.status == 429:
                delay = (response.getheader("Retry-After") or "").strip()
                if re.fullmatch(r"[0-9]{1,5}", delay) and int(delay) > 3600:
                    return DeliveryOutcome(OutboxStatus.FAILED, "SLACK_RETRY_WINDOW_EXCEEDED")
                retry = max(1, int(delay)) if re.fullmatch(r"[0-9]{1,5}", delay) else 30
                return DeliveryOutcome(OutboxStatus.PENDING, "SLACK_RATE_LIMITED", retry)
            if 400 <= response.status < 500 and response.status != 408:
                return DeliveryOutcome(OutboxStatus.FAILED, "SLACK_REJECTED")
            return DeliveryOutcome(OutboxStatus.UNKNOWN, "SLACK_RESPONSE_UNCERTAIN")
        except (OSError, http.client.HTTPException):
            # A request can succeed remotely before the client sees the response.
            return DeliveryOutcome(OutboxStatus.UNKNOWN, "SLACK_DELIVERY_UNCERTAIN")
        finally:
            conn.close()
