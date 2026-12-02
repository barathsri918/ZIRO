"""Stage 5 tests: dashboard password gate, masked phones, retry/cancel, and allowlist test send."""

from cryptography.fernet import Fernet
import pytest

from agent.notifications.config import CONSENT_TEXT_VERSION, NotificationConfig
from agent.notifications.dashboard import (
    cancel_pending_notification,
    get_masked_dashboard_rows,
    retry_failed_notification,
    send_test_message,
    verify_dashboard_password,
)
from agent.notifications.providers.fake import FakeProvider
from agent.notifications.repository import NotificationRepository


def _cfg(tmp_path, **overrides) -> NotificationConfig:
    defaults = dict(
        notify_mode="sandbox",
        database_url=f"sqlite:///{tmp_path / 'stage5.db'}",
        data_encryption_key=Fernet.generate_key().decode("utf-8"),
        dashboard_password="correct-horse-battery-staple",
        test_number_allowlist=("+919876543210",),
        retention_days=90,
        offsets_days=(2, 1, 0),
        send_hour_ist=9,
        timezone_name="Asia/Kolkata",
        quiet_hour_start=8,
        quiet_hour_end=20,
        sending_timeout_seconds=300,
        twilio_account_sid="",
        twilio_auth_token="",
        twilio_whatsapp_from="",
        twilio_sms_from="",
        twilio_wa_template_en="",
        twilio_wa_template_hi="",
        twilio_status_callback_url="",
    )
    defaults.update(overrides)
    return NotificationConfig(**defaults)  # type: ignore[arg-type]


def test_dashboard_password_gate_fails_closed():
    ok_unset, msg = verify_dashboard_password("", "anything")
    assert ok_unset is False
    assert "DASHBOARD_PASSWORD" in msg

    ok_wrong, _ = verify_dashboard_password("secret", "wrong")
    assert ok_wrong is False

    ok_right, _ = verify_dashboard_password("secret", "secret")
    assert ok_right is True


def test_masked_dashboard_rows_and_retry_cancel(tmp_path):
    cfg = _cfg(tmp_path)
    repo = NotificationRepository(cfg.database_url, cfg.data_encryption_key)
    cid = repo.create_contact(
        patient_name="Sunita",
        phone_e164="+919876543210",
        preferred_language="English",
        preferred_channel="WhatsApp",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    aid = repo.create_appointment(
        patient_contact_id=cid,
        appointment_date="2026-12-25",
        department="Medicine OPD",
    )
    lid_fail = repo.insert_notification_log(
        appointment_id=aid,
        channel="WhatsApp",
        offset_label="T-2d",
        scheduled_time="2026-12-23T03:30:00+00:00",
        delivery_status="failed",
        last_error="Transient error for +919876543210",
    )
    lid_pend = repo.insert_notification_log(
        appointment_id=aid,
        channel="WhatsApp",
        offset_label="T-1d",
        scheduled_time="2026-12-24T03:30:00+00:00",
        delivery_status="pending",
    )
    assert lid_fail is not None and lid_pend is not None

    rows = get_masked_dashboard_rows(repo)
    assert all("+919876543210" not in str(r) for r in rows)
    assert rows[0]["phone_masked"] == "+91 ******3210"

    assert retry_failed_notification(repo, lid_fail) is True
    assert repo.get_log_with_context(lid_fail)["delivery_status"] == "pending"

    assert cancel_pending_notification(repo, lid_pend) is True
    assert repo.get_log_with_context(lid_pend)["delivery_status"] == "cancelled"


def test_send_test_message_allowlist_confirm_and_mode_checks(tmp_path):
    fake = FakeProvider(mode="accept")
    cfg_dry = _cfg(tmp_path, notify_mode="dry_run")
    with pytest.raises(ValueError, match="sandbox"):
        send_test_message(
            cfg_dry,
            raw_phone="+919876543210",
            channel="WhatsApp",
            language="English",
            confirmed=True,
            provider_factory=lambda _c, _cfg: fake,
        )

    cfg_sb = _cfg(tmp_path, notify_mode="sandbox")
    with pytest.raises(ValueError, match="confirm"):
        send_test_message(
            cfg_sb,
            raw_phone="+919876543210",
            channel="WhatsApp",
            language="English",
            confirmed=False,
            provider_factory=lambda _c, _cfg: fake,
        )

    with pytest.raises(ValueError, match="TEST_NUMBER_ALLOWLIST"):
        send_test_message(
            cfg_sb,
            raw_phone="+919999999999",
            channel="WhatsApp",
            language="English",
            confirmed=True,
            provider_factory=lambda _c, _cfg: fake,
        )

    res = send_test_message(
        cfg_sb,
        raw_phone="+919876543210",
        channel="WhatsApp",
        language="English",
        confirmed=True,
        provider_factory=lambda _c, _cfg: fake,
    )
    assert res.accepted is True
    assert len(fake.sent_calls) == 1
