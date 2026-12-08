"""Optional authenticated webhook queue. Poll Telegram until explicitly activated."""
from urllib.parse import urlsplit
import requests
from science_sources import env


class ApprovalQueue:
    def __init__(self, base, token):
        parsed = urlsplit(base)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or
                parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError("Invalid APPROVAL_QUEUE_URL")
        if len(token) < 32:
            raise ValueError("Invalid APPROVAL_QUEUE_TOKEN")
        self.base = base.rstrip("/")
        self.token = token

    @classmethod
    def active(cls, tg):
        base, token = env("APPROVAL_QUEUE_URL"), env("APPROVAL_QUEUE_TOKEN")
        if not base and not token:
            return None
        if not base or not token:
            raise RuntimeError("Approval queue configuration incomplete")
        queue = cls(base, token)
        info = tg.call("getWebhookInfo")
        current = info.get("url", "")
        if not current:
            return None
        if current != queue.base + "/telegram":
            raise RuntimeError("Unexpected Telegram webhook; approvals stopped")
        return queue

    def request(self, method, path, **kwargs):
        try:
            response = requests.request(method, self.base + path,
                headers={"Authorization": "Bearer " + self.token},
                timeout=(5, 15), allow_redirects=False, **kwargs)
            if response.status_code != 200:
                raise RuntimeError("Approval queue HTTP " + str(response.status_code))
            return response.json()
        except (requests.RequestException, ValueError):
            raise RuntimeError("Approval queue unavailable") from None

    def updates(self):
        value = self.request("GET", "/queue")
        if (not isinstance(value, list) or len(value) > 100 or
                any(not isinstance(x, dict) or type(x.get("update_id")) is not int or
                    not isinstance(x.get("callback_query"), dict) for x in value)):
            raise RuntimeError("Invalid approval queue response")
        ids = [x["update_id"] for x in value]
        if ids != sorted(set(ids)):
            raise RuntimeError("Invalid approval queue order")
        return value

    def ack(self, ids):
        if ids and self.request("POST", "/ack", json={"ids": ids}) != {"ok": True}:
            raise RuntimeError("Approval queue acknowledgement failed")
