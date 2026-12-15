import json
import pytest
from party_android_push import payload, configured

@pytest.mark.parametrize("kind", ["security", "chat", "support", "receipt", "staff_receipt", "staff_done", "reminder", "invite", "collection_opened", "update"])
def test_refresh_payload_is_bounded(kind):
    job = dict(kind=kind, token="test-token", event="security:private-request" if kind=="security" else "opaque-event",
               sound=True, expires=1000, uid=123456789, code="654321", device_label="private-device")
    result = payload(job, now=100)
    assert result["message"]["android"]["ttl"] == "300s"
    assert result["message"]["data"]["type"] == "refresh"
    serialized = json.dumps(result)
    for private in ("123456789", "654321", "private-device", "private-request"):
        assert private not in serialized
    assert payload(job, now=999)["message"]["android"]["ttl"] == "1s"
    assert payload(job, now=1001)["message"]["android"]["ttl"] == "0s"

def test_fcm_environment_opt_in(monkeypatch):
    monkeypatch.setenv("SCM_PARTY_FCM_PROJECT", "scm-party")
    monkeypatch.setenv("SCM_PARTY_FCM_CREDENTIALS_JSON", "{}")
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.setenv("SCM_PARTY_FCM_ENABLED", "0")
    assert not configured()
    monkeypatch.setenv("SCM_PARTY_FCM_ENABLED", "1")
    assert configured()
    monkeypatch.delenv("SCM_PARTY_FCM_CREDENTIALS_JSON")
    assert not configured()
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/test/credentials.json")
    assert configured()
