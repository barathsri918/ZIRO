"""Stage 4 tests: worker retries/batch-halt/dry_run + FastAPI webhook signature & STOP opt-out."""

from datetime import datetime, timezone
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from agent.notifications.config import CONSENT_TEXT_VERSION, NotificationConfig
from agent.notifications.providers.fake import FakeProvider
from agent.notifications.repository import NotificationRepository
from agent.notifications.scheduler import schedule_appointment_reminders
from agent.notifications.webhook import create_webhook_app
from agent.notifications.worker import process_due_reminders


def _cfg(tmp_path, **overrides) -> NotificationConfig:
    defaults = dict(
        notify_mode="sandbox",
        database_url=f"sqlite:///{tmp_path / 'stage4.db'}",
        data_encryption_key=Fernet.generate_key().decode("utf-8"),
        dashboard_password="secret",
        test_number_allowlist=("+919876543210",),
        retention_days=90,
        offsets_days=(0,),
        send_hour_ist=9,
        timezone_name="Asia/Kolkata",
        quiet_hour_start=8,
        quiet_hour_end=20,
        sending_timeout_seconds=300,
        twilio_account_sid="AC1234567890abcdef1234567890abcdef",
        twilio_auth_token="test_webhook_auth_token_12345",
        twilio_whatsapp_from="+14155238886",
        twilio_sms_from="+15005550006",
        twilio_wa_template_en="",
        twilio_wa_template_hi="",
        twilio_status_callback_url="",
    )
    defaults.update(overrides)
    return NotificationConfig(**defaults)  # type: ignore[arg-type]


def _seed_due_log(repo: NotificationRepository, cfg: NotificationConfig) -> tuple[int, int]:
    cid = repo.create_contact(
        patient_name="Aarav",
        phone_e164="+919876543210",
        preferred_language="English",
        preferred_channel="WhatsApp",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    aid = repo.create_appointment(
        patient_contact_id=cid,
        appointment_date="2026-12-20",
        department="Medicine OPD",
    )
    lid = repo.insert_notification_log(
        appointment_id=aid,
        channel="WhatsApp",
        offset_label="T-0",
        scheduled_time="2026-12-20T03:30:00+00:00",
    )
    assert lid is not None
    return cid, lid


def test_dry_run_mode_sends_nothing_and_logs(tmp_path):
    cfg = _cfg(tmp_path, notify_mode="dry_run")
    repo = NotificationRepository(cfg.database_url, cfg.data_encryption_key)
    _seed_due_log(repo, cfg)
    fake = FakeProvider(mode="accept")

    summary = process_due_reminders(
        repo,
        cfg,
        provider_factory=lambda _ch, _c: fake,
        now_utc=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        sleep_fn=lambda _s: None,
    )
    assert summary.dry_run_count == 1
    assert len(fake.sent_calls) == 0


def test_retry_stops_at_3_attempts_and_skips_non_retryable(tmp_path):
    cfg = _cfg(tmp_path, notify_mode="sandbox")
    repo = NotificationRepository(cfg.database_url, cfg.data_encryption_key)
    _, lid_transient = _seed_due_log(repo, cfg)

    transient_provider = FakeProvider(mode="transient_fail")
    res1 = process_due_reminders(
        repo,
        cfg,
        provider_factory=lambda _ch, _c: transient_provider,
        now_utc=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        sleep_fn=lambda _s: None,
    )
    assert res1.failed == 1
    assert len(transient_provider.sent_calls) == 3
    assert repo.get_log_with_context(lid_transient)["attempt_count"] == 3

    # Permanent error must NOT retry.
    _, lid_perm = _seed_due_log(repo, cfg)
    perm_provider = FakeProvider(mode="permanent_fail")
    res2 = process_due_reminders(
        repo,
        cfg,
        provider_factory=lambda _ch, _c: perm_provider,
        now_utc=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        sleep_fn=lambda _s: None,
    )
    assert res2.failed == 1
    assert len(perm_provider.sent_calls) == 1
    assert repo.get_log_with_context(lid_perm)["attempt_count"] == 1


def test_webhook_rejects_invalid_signature_and_handles_stop_and_delivered(tmp_path):
    cfg = _cfg(tmp_path)
    repo = NotificationRepository(cfg.database_url, cfg.data_encryption_key)
    cid, lid = _seed_due_log(repo, cfg)
    fake = FakeProvider(mode="accept")

    process_due_reminders(
        repo,
        cfg,
        provider_factory=lambda _ch, _c: fake,
        now_utc=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        sleep_fn=lambda _s: None,
    )
    row_after_send = repo.get_log_with_context(lid)
    assert row_after_send["delivery_status"] == "sent"
    msg_sid = row_after_send["provider_message_id"]

    # Add a future pending reminder so we can verify STOP cancels it.
    future_outcome = schedule_appointment_reminders(
        repo,
        cfg,
        contact_id=cid,
        raw_appointment_date="28/12/2026",
        department="Surgery OPD",
        now_utc=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
    )
    assert future_outcome.scheduled is True

    app = create_webhook_app(repo=repo, config=cfg)
    client = TestClient(app)
    validator = RequestValidator(cfg.twilio_auth_token)

    # 1. Invalid signature -> 403
    bad_resp = client.post(
        "/twilio/status",
        data={"MessageSid": msg_sid, "MessageStatus": "delivered"},
        headers={"X-Twilio-Signature": "invalid"},
    )
    assert bad_resp.status_code == 403

    # 2. Valid signature on status callback -> updates to 'delivered'
    status_data = {"MessageSid": msg_sid, "MessageStatus": "delivered"}
    status_sig = validator.compute_signature("http://testserver/twilio/status", status_data)
    ok_status = client.post(
        "/twilio/status",
        data=status_data,
        headers={"X-Twilio-Signature": status_sig},
    )
    assert ok_status.status_code == 200
    assert repo.get_log_with_context(lid)["delivery_status"] == "delivered"

    # 3. Valid signature on inbound STOP -> opts out and cancels pending reminders
    stop_data = {"From": "whatsapp:+919876543210", "Body": "STOP"}
    stop_sig = validator.compute_signature("http://testserver/twilio/inbound", stop_data)
    ok_stop = client.post(
        "/twilio/inbound",
        data=stop_data,
        headers={"X-Twilio-Signature": stop_sig},
    )
    assert ok_stop.status_code == 200
    assert ok_stop.json()["opted_out"] is True
    assert ok_stop.json()["cancelled_pending"] == 1
