"""Tests for automated text-only WhatsApp follow-up reminder scheduling."""

import sqlite3
from datetime import datetime
from types import SimpleNamespace

import pytest
from twilio.base.exceptions import TwilioRestException

from agent.reminder_scheduler import (
    FollowUpReminderScheduler,
    IST,
)


class _FakeMessages:
    def __init__(self, *, sid: str = "SM1234567890abcdef1234567890abcdef", status: str = "queued", exc: Exception | None = None):
        self.sid = sid
        self.status = status
        self.exc = exc
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(sid=self.sid, status=self.status)

    def __call__(self, sid: str):
        parent = self

        class _Fetcher:
            def fetch(self_inner):
                return SimpleNamespace(sid=sid, status=parent.status, error_message=None)

        return _Fetcher()


class _FakeTwilioClient:
    def __init__(self, messages: _FakeMessages):
        self.messages = messages


def _make_scheduler(tmp_path, *, now: datetime | None = None, fake_messages: _FakeMessages | None = None):
    db_path = tmp_path / "reminders.db"
    fixed_now = now or datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    msgs = fake_messages or _FakeMessages()
    sched = FollowUpReminderScheduler(
        db_path=db_path,
        twilio_client_factory=lambda: _FakeTwilioClient(msgs),
        now_fn=lambda: fixed_now,
    )
    return sched, db_path, msgs


def test_valid_reminder_scheduling(tmp_path):
    sched, _, _ = _make_scheduler(tmp_path)
    sched.start()
    try:
        rec = sched.schedule_reminder(
            raw_phone="+91 98765 43210",
            consent_given=True,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026 at Medicine OPD.",
            language="English",
        )
        assert rec.status == "pending"
        assert rec.phone_e164 == "+919876543210"
        assert rec.appointment_date == "2026-12-20"
        assert rec.scheduled_at == "2026-12-19T09:00:00+05:30"
        assert rec.department == "Medicine OPD"
        assert sched.scheduler.get_job(f"followup_{rec.id}") is not None
    finally:
        sched.shutdown(wait=False)


def test_missing_or_unverified_follow_up_date(tmp_path):
    sched, _, _ = _make_scheduler(tmp_path)
    with pytest.raises(ValueError, match="No follow-up date"):
        sched.schedule_reminder(
            raw_phone="+919876543210",
            consent_given=True,
            follow_up_date=None,
            follow_up_department="Medicine OPD",
            source_text="Discharge summary without follow-up date.",
        )

    with pytest.raises(ValueError, match="verified"):
        sched.schedule_reminder(
            raw_phone="+919876543210",
            consent_given=True,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Discharge summary with no date mentioned.",
        )


def test_invalid_phone_number(tmp_path):
    sched, _, _ = _make_scheduler(tmp_path)
    with pytest.raises(ValueError, match="Invalid mobile number|not valid"):
        sched.schedule_reminder(
            raw_phone="12345",
            consent_given=True,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026.",
        )


def test_missing_consent(tmp_path):
    sched, _, _ = _make_scheduler(tmp_path)
    with pytest.raises(ValueError, match="consent"):
        sched.schedule_reminder(
            raw_phone="+919876543210",
            consent_given=False,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026.",
        )


def test_past_reminder_time_rejected(tmp_path):
    # Current time is Dec 19, 2026 at 10:00 AM IST; 1 day before Dec 20 at 9:00 AM is already past.
    now = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
    sched, _, _ = _make_scheduler(tmp_path, now=now)
    with pytest.raises(ValueError, match="in the past"):
        sched.schedule_reminder(
            raw_phone="+919876543210",
            consent_given=True,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026.",
            timing_option="1 day before at 9:00 AM",
        )


def test_duplicate_scheduling_prevented(tmp_path):
    sched, _, _ = _make_scheduler(tmp_path)
    sched.schedule_reminder(
        raw_phone="+919876543210",
        consent_given=True,
        follow_up_date="20-12-2026",
        follow_up_department="Medicine OPD",
        source_text="Follow up on 20-12-2026.",
    )
    with pytest.raises(ValueError, match="already scheduled"):
        sched.schedule_reminder(
            raw_phone="+91 98765 43210",
            consent_given=True,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026.",
        )


def test_scheduler_restart_recovers_pending_jobs(tmp_path):
    sched1, db_path, _ = _make_scheduler(tmp_path)
    sched1.start()
    rec = sched1.schedule_reminder(
        raw_phone="+919876543210",
        consent_given=True,
        follow_up_date="20-12-2026",
        follow_up_department="Cardiology",
        source_text="Follow up on 20-12-2026.",
    )
    sched1.shutdown(wait=False)

    # Simulate application restart with a fresh scheduler instance on the same SQLite DB.
    sched2 = FollowUpReminderScheduler(
        db_path=db_path,
        now_fn=lambda: datetime(2026, 12, 10, 10, 0, tzinfo=IST),
    )
    sched2.start()
    try:
        job = sched2.scheduler.get_job(f"followup_{rec.id}")
        assert job is not None
    finally:
        sched2.shutdown(wait=False)


def test_twilio_api_failure_records_failed_and_does_not_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "super_secret_auth_token_123456")
    monkeypatch.delenv("TWILIO_WHATSAPP_TEMPLATE_SID", raising=False)

    exc = TwilioRestException(
        status=400,
        uri="/Messages.json",
        msg="Failed for +919876543210 with token super_secret_auth_token_123456",
        code=63016,
    )
    fake_msgs = _FakeMessages(exc=exc)
    sched, _, _ = _make_scheduler(tmp_path, fake_messages=fake_msgs)

    rec = sched.schedule_reminder(
        raw_phone="+919876543210",
        consent_given=True,
        follow_up_date="20-12-2026",
        follow_up_department="Medicine OPD",
        source_text="Follow up on 20-12-2026.",
    )
    after = sched.execute_reminder(rec.id)
    assert after is not None
    assert after.status == "failed"
    assert after.failure_reason is not None
    assert "super_secret_auth_token_123456" not in after.failure_reason
    assert len(fake_msgs.calls) == 1

    # Re-executing a failed reminder must NOT auto-send again.
    sched.execute_reminder(rec.id)
    assert len(fake_msgs.calls) == 1


def test_successful_send_text_only_and_status_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
    monkeypatch.delenv("TWILIO_WHATSAPP_TEMPLATE_SID", raising=False)

    fake_msgs = _FakeMessages(sid="SMabcdef1234567890abcdef1234567890", status="queued")
    sched, _, _ = _make_scheduler(tmp_path, fake_messages=fake_msgs)

    rec = sched.schedule_reminder(
        raw_phone="+919876543210",
        consent_given=True,
        follow_up_date="20-12-2026",
        follow_up_department="Medicine OPD",
        source_text="Follow up on 20-12-2026 at Medicine OPD.",
    )
    sent_rec = sched.execute_reminder(rec.id)
    assert sent_rec is not None
    # Twilio acceptance ('queued') must be recorded as 'sent', NOT 'delivered'.
    assert sent_rec.status == "sent"
    assert sent_rec.twilio_message_sid == "SMabcdef1234567890abcdef1234567890"
    assert len(fake_msgs.calls) == 1
    call_kwargs = fake_msgs.calls[0]
    assert call_kwargs["to"] == "whatsapp:+919876543210"
    assert "media_url" not in call_kwargs
    assert "20 Dec 2026" in call_kwargs["body"]

    # Delivery status only becomes 'delivered' when Twilio explicitly reports 'delivered'.
    fake_msgs.status = "delivered"
    delivered_rec = sched.refresh_delivery_status(rec.id)
    assert delivered_rec is not None
    assert delivered_rec.status == "delivered"


def test_no_sensitive_medical_info_stored(tmp_path):
    sched, db_path, _ = _make_scheduler(tmp_path)
    sched.schedule_reminder(
        raw_phone="+919876543210",
        consent_given=True,
        follow_up_date="20-12-2026",
        follow_up_department="Medicine OPD",
        source_text=(
            "Diagnosis: Acute Pneumonia. Medicines: Tab Azithromycin 500 mg OD. "
            "Follow up on 20-12-2026 at Medicine OPD."
        ),
    )

    with sqlite3.connect(str(db_path)) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(follow_up_reminders)").fetchall()}
        assert cols == {
            "id",
            "phone_e164",
            "appointment_date",
            "scheduled_at",
            "language",
            "department",
            "channel",
            "status",
            "twilio_message_sid",
            "created_at",
            "failure_reason",
        }
        rows = conn.execute("SELECT * FROM follow_up_reminders").fetchall()
        serialized = str(rows)
        assert "Pneumonia" not in serialized
        assert "Azithromycin" not in serialized


def test_save_patient_details_and_schedule_24h_6h_reminders(tmp_path):
    sched, db_path, _ = _make_scheduler(tmp_path)
    sched.start()
    try:
        patient = sched.save_patient_details(
            patient_name="Ramesh Kumar",
            raw_phone="+91 98765 43210",
            reminder_timings=["24 hours before", "6 hours before"],
            consent_given=True,
        )
        assert patient.patient_name == "Ramesh Kumar"
        assert patient.phone_e164 == "+919876543210"
        assert patient.reminder_timings == ["24 hours before", "6 hours before"]

        latest = sched.repo.get_latest_patient_contact()
        assert latest is not None
        assert latest.patient_name == "Ramesh Kumar"

        records, notes = sched.schedule_reminders_for_patient(
            patient=patient,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026 at Medicine OPD.",
            language="English",
        )
        assert len(records) == 2
        assert notes == []
        scheduled_times = {r.scheduled_at for r in records}
        assert scheduled_times == {
            "2026-12-19T09:00:00+05:30",
            "2026-12-20T03:00:00+05:30",
        }
        for r in records:
            assert sched.scheduler.get_job(f"followup_{r.id}") is not None

        # Re-running does not create duplicate active reminders.
        records_again, notes_again = sched.schedule_reminders_for_patient(
            patient=patient,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026 at Medicine OPD.",
            language="English",
        )
        assert records_again == []
        assert len(notes_again) == 2
    finally:
        sched.shutdown(wait=False)


def test_immediate_and_scheduled_reminders_for_patient(tmp_path, monkeypatch):
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
    monkeypatch.delenv("TWILIO_WHATSAPP_TEMPLATE_SID", raising=False)

    fake_msgs = _FakeMessages(sid="SMimm1234567890abcdef1234567890ab", status="queued")
    sched, _, _ = _make_scheduler(tmp_path, fake_messages=fake_msgs)
    sched.start()
    try:
        patient = sched.save_patient_details(
            patient_name="Sita Devi",
            raw_phone="+91 98765 43210",
            reminder_timings=["24 hours before"],
            consent_given=True,
        )
        records, notes = sched.schedule_reminders_for_patient(
            patient=patient,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026 at Medicine OPD.",
            language="English",
            send_immediately=True,
        )
        assert notes == []
        assert len(records) == 2

        imm_rec, sched_rec = records[0], records[1]
        assert imm_rec.status == "sent"
        assert imm_rec.twilio_message_sid == "SMimm1234567890abcdef1234567890ab"
        assert imm_rec.scheduled_at == "2026-12-10T10:00:00+05:30"
        assert len(fake_msgs.calls) == 1
        assert "20 Dec 2026" in fake_msgs.calls[0]["body"]

        assert sched_rec.status == "pending"
        assert sched_rec.scheduled_at == "2026-12-19T09:00:00+05:30"
        assert sched.scheduler.get_job(f"followup_{sched_rec.id}") is not None
    finally:
        sched.shutdown(wait=False)


def test_immediate_reminder_runs_even_when_24h_slot_is_past(tmp_path, monkeypatch):
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
    monkeypatch.delenv("TWILIO_WHATSAPP_TEMPLATE_SID", raising=False)

    # Appointment is tomorrow (Dec 20), now is Dec 19 at 10:00 AM -> 24h-before 9:00 AM slot already passed.
    now = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
    fake_msgs = _FakeMessages(sid="SMsame00000000000000000000000000", status="queued")
    sched, _, _ = _make_scheduler(tmp_path, now=now, fake_messages=fake_msgs)
    sched.start()
    try:
        patient = sched.save_patient_details(
            patient_name="Sita Devi",
            raw_phone="+919876543210",
            reminder_timings=["24 hours before"],
            consent_given=True,
        )
        records, notes = sched.schedule_reminders_for_patient(
            patient=patient,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026 at Medicine OPD.",
            language="English",
            send_immediately=True,
        )
        assert len(records) == 1
        assert records[0].status == "sent"
        assert len(notes) == 1
        assert "in the past" in notes[0]
        assert len(fake_msgs.calls) == 1
    finally:
        sched.shutdown(wait=False)


def test_sms_and_whatsapp_immediate_and_scheduled_reminders(tmp_path, monkeypatch):
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
    monkeypatch.setenv("TWILIO_SMS_FROM", "+15105097915")
    monkeypatch.delenv("TWILIO_WHATSAPP_TEMPLATE_SID", raising=False)

    fake_msgs = _FakeMessages(sid="SMdual1234567890abcdef1234567890", status="queued")
    sched, _, _ = _make_scheduler(tmp_path, fake_messages=fake_msgs)
    sched.start()
    try:
        patient = sched.save_patient_details(
            patient_name="Sita Devi",
            raw_phone="+91 98765 43210",
            reminder_timings=["24 hours before"],
            reminder_channels=["whatsapp", "sms"],
            consent_given=True,
        )
        assert patient.reminder_channels == ["whatsapp", "sms"]

        records, notes = sched.schedule_reminders_for_patient(
            patient=patient,
            follow_up_date="20-12-2026",
            follow_up_department="Medicine OPD",
            source_text="Follow up on 20-12-2026 at Medicine OPD.",
            language="English",
            send_immediately=True,
        )
        assert notes == []
        assert len(records) == 4

        sent_records = [r for r in records if r.status == "sent"]
        pending_records = [r for r in records if r.status == "pending"]
        assert {r.channel for r in sent_records} == {"whatsapp", "sms"}
        assert {r.channel for r in pending_records} == {"whatsapp", "sms"}

        assert len(fake_msgs.calls) == 2
        wa_call = next(c for c in fake_msgs.calls if c["to"].startswith("whatsapp:"))
        sms_call = next(c for c in fake_msgs.calls if not c["to"].startswith("whatsapp:"))

        assert wa_call["from_"] == "whatsapp:+14155238886"
        assert wa_call["to"] == "whatsapp:+919876543210"
        assert "20 Dec 2026" in wa_call["body"]

        assert sms_call["from_"] == "+15105097915"
        assert sms_call["to"] == "+919876543210"
        assert "content_sid" not in sms_call
        assert "20 Dec 2026" in sms_call["body"]
    finally:
        sched.shutdown(wait=False)


def test_sms_missing_from_number_records_failed(tmp_path, monkeypatch):
    monkeypatch.delenv("TWILIO_SMS_FROM", raising=False)
    fake_msgs = _FakeMessages()
    sched, _, _ = _make_scheduler(tmp_path, fake_messages=fake_msgs)

    rec = sched.send_immediate_reminder(
        raw_phone="+919876543210",
        consent_given=True,
        follow_up_date="20-12-2026",
        follow_up_department="Medicine OPD",
        source_text="Follow up on 20-12-2026 at Medicine OPD.",
        channel="sms",
    )
    assert rec is not None
    assert rec.channel == "sms"
    assert rec.status == "failed"
    assert "TWILIO_SMS_FROM" in (rec.failure_reason or "")
    assert len(fake_msgs.calls) == 0
