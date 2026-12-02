"""Stage 3 unit tests: scheduler, quiet hours, stale offsets, and mocked Twilio providers."""

from datetime import datetime, timezone
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
import pytest
from twilio.base.exceptions import TwilioRestException

from agent.notifications.config import CONSENT_TEXT_VERSION, NotificationConfig
from agent.notifications.providers.twilio_provider import TwilioSMS, TwilioWhatsApp
from agent.notifications.repository import NotificationRepository
from agent.notifications.scheduler import build_reminder_message, schedule_appointment_reminders


def _make_config(tmp_path, **overrides) -> NotificationConfig:
    defaults = dict(
        notify_mode="sandbox",
        database_url=f"sqlite:///{tmp_path / 'stage3.db'}",
        data_encryption_key=Fernet.generate_key().decode("utf-8"),
        dashboard_password="secret",
        test_number_allowlist=("+919876543210",),
        retention_days=90,
        offsets_days=(2, 1, 0),
        send_hour_ist=9,
        timezone_name="Asia/Kolkata",
        quiet_hour_start=8,
        quiet_hour_end=20,
        sending_timeout_seconds=300,
        twilio_account_sid="AC1234567890abcdef1234567890abcdef",
        twilio_auth_token="super_secret_token_12345",
        twilio_whatsapp_from="+14155238886",
        twilio_sms_from="+15005550006",
        twilio_wa_template_en="HX11111111111111111111111111111111",
        twilio_wa_template_hi="HX22222222222222222222222222222222",
        twilio_status_callback_url="https://example.com/twilio/status",
    )
    defaults.update(overrides)
    return NotificationConfig(**defaults)  # type: ignore[arg-type]


def test_quiet_hours_and_stale_offsets_skipped(tmp_path):
    cfg = _make_config(tmp_path, send_hour_ist=23)  # Out of quiet hours -> clamped to 19:00 IST
    repo = NotificationRepository(cfg.database_url, cfg.data_encryption_key)
    cid = repo.create_contact(
        patient_name="Ramesh",
        phone_e164="+919876543210",
        preferred_language="English",
        preferred_channel="WhatsApp",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )

    # Now = 2026-12-19 10:00 IST, Appointment = 2026-12-20
    # T-2d (Dec 18 19:00 IST) and T-1d (Dec 19 19:00 IST is future; wait let's set now = Dec 19 20:00 IST)
    ist = ZoneInfo("Asia/Kolkata")
    now_utc = datetime(2026, 12, 19, 20, 0, tzinfo=ist).astimezone(timezone.utc)

    outcome = schedule_appointment_reminders(
        repo,
        cfg,
        contact_id=cid,
        raw_appointment_date="20/12/2026",
        department="Medicine OPD",
        now_utc=now_utc,
    )
    assert outcome.scheduled is True
    assert set(outcome.skipped_offsets) == {"T-2d", "T-1d"}

    rows = repo.list_dashboard_rows()
    by_offset = {r["offset_label"]: r for r in rows}
    assert by_offset["T-2d"]["delivery_status"] == "skipped"
    assert by_offset["T-1d"]["delivery_status"] == "skipped"
    assert by_offset["T-0"]["delivery_status"] == "pending"

    sched_ist = datetime.fromisoformat(by_offset["T-0"]["scheduled_time"]).astimezone(ist)
    assert 8 <= sched_ist.hour < 20


def test_missing_past_date_and_no_consent_not_scheduled(tmp_path):
    cfg = _make_config(tmp_path)
    repo = NotificationRepository(cfg.database_url, cfg.data_encryption_key)
    cid_no_consent = repo.create_contact(
        patient_name=None,
        phone_e164="+919876543210",
        preferred_language="English",
        preferred_channel="SMS",
        consent_given=False,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    assert not schedule_appointment_reminders(
        repo, cfg, contact_id=cid_no_consent, raw_appointment_date="20/12/2026", department="OPD"
    ).scheduled

    cid_ok = repo.create_contact(
        patient_name=None,
        phone_e164="+919876543210",
        preferred_language="English",
        preferred_channel="SMS",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    assert not schedule_appointment_reminders(
        repo, cfg, contact_id=cid_ok, raw_appointment_date=None, department="OPD"
    ).scheduled
    assert not schedule_appointment_reminders(
        repo, cfg, contact_id=cid_ok, raw_appointment_date="01/01/2020", department="OPD"
    ).scheduled


def test_reschedule_cancels_previous_pending_and_message_is_non_clinical(tmp_path):
    cfg = _make_config(tmp_path)
    repo = NotificationRepository(cfg.database_url, cfg.data_encryption_key)
    cid = repo.create_contact(
        patient_name="Priya",
        phone_e164="+919876543210",
        preferred_language="Hindi",
        preferred_channel="SMS",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    now_utc = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    first = schedule_appointment_reminders(
        repo, cfg, contact_id=cid, raw_appointment_date="20/12/2026", department="ENT OPD", now_utc=now_utc
    )
    second = schedule_appointment_reminders(
        repo,
        cfg,
        contact_id=cid,
        raw_appointment_date="25/12/2026",
        department="ENT OPD",
        now_utc=now_utc,
        replace_appointment_id=first.appointment_id,
    )
    assert second.scheduled is True
    rows = repo.list_dashboard_rows()
    old_statuses = {r["delivery_status"] for r in rows if r["appointment_id"] == first.appointment_id}
    assert old_statuses == {"cancelled"}

    msg_en = build_reminder_message(appointment_date="2026-12-25", department="ENT OPD", language="English")
    msg_hi = build_reminder_message(appointment_date="2026-12-25", department="ENT OPD", language="Hindi")
    assert "discharge documents" in msg_en
    assert "डिस्चार्ज दस्तावेज़" in msg_hi
    for forbidden in ("medicine", "diagnosis", "Paracetamol", "report"):
        assert forbidden.lower() not in msg_en.lower()


def test_mocked_twilio_whatsapp_live_template_and_auth_redaction(tmp_path):
    mock_client = MagicMock()
    mock_client.messages.create.return_value = MagicMock(sid="SM1234567890abcdef1234567890abcdef")

    cfg_live = _make_config(tmp_path, notify_mode="live")
    wa = TwilioWhatsApp(cfg_live, client=mock_client)
    res = wa.send(
        "+919876543210",
        "WhatsApp",
        "fallback",
        language="Hindi",
        appointment_date="25 Dec 2026",
        department="ENT OPD",
    )
    assert res.accepted is True
    assert res.delivery_status == "sent"
    call_kwargs = mock_client.messages.create.call_args.kwargs
    assert call_kwargs["content_sid"] == cfg_live.twilio_wa_template_hi

    # Auth failure must set fatal_batch_error=True and redact SID/token.
    mock_client.messages.create.side_effect = TwilioRestException(
        status=401,
        uri="/Accounts/AC1234567890abcdef1234567890abcdef/Messages.json",
        msg="Authenticate failed with super_secret_token_12345",
        code=20003,
    )
    sms = TwilioSMS(cfg_live, client=mock_client)
    err_res = sms.send("+919876543210", "SMS", "Hello")
    assert err_res.accepted is False
    assert err_res.fatal_batch_error is True
    assert err_res.retryable is False
    assert "AC1234567890abcdef1234567890abcdef" not in (err_res.error or "")
    assert "super_secret_token_12345" not in (err_res.error or "")
