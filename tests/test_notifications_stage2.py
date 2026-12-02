"""Stage 2 unit tests: config, database, repository, phone validator, FakeProvider."""

import sqlite3
from cryptography.fernet import Fernet
import pytest

from agent.notifications.config import CONSENT_TEXT_VERSION, redact_secrets
from agent.notifications.phone import mask_phone, validate_and_normalize_phone
from agent.notifications.providers.fake import FakeProvider
from agent.notifications.repository import NotificationRepository


@pytest.fixture()
def repo(tmp_path):
    key = Fernet.generate_key().decode("utf-8")
    db_url = f"sqlite:///{tmp_path / 'test_notify.db'}"
    return NotificationRepository(database_url=db_url, encryption_key=key)


def test_phone_validation_e164_and_masking():
    e164 = validate_and_normalize_phone("+91 98765 43210")
    assert e164 == "+919876543210"
    assert mask_phone(e164) == "+91 ******3210"

    with pytest.raises(ValueError):
        validate_and_normalize_phone("12345")


def test_phone_encrypted_at_rest_and_unique_constraint(repo, tmp_path):
    contact_id = repo.create_contact(
        patient_name="Aarav",
        phone_e164="+919876543210",
        preferred_language="English",
        preferred_channel="WhatsApp",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    # Raw DB row must not contain plaintext phone number.
    raw_conn = sqlite3.connect(tmp_path / "test_notify.db")
    raw_phone = raw_conn.execute(
        "SELECT phone_e164 FROM patient_contacts WHERE id = ?", (contact_id,)
    ).fetchone()[0]
    raw_conn.close()
    assert "+919876543210" not in raw_phone

    contact = repo.get_contact(contact_id)
    assert contact is not None
    assert contact["phone_e164"] == "+919876543210"

    appt_id = repo.create_appointment(
        patient_contact_id=contact_id,
        appointment_date="2026-12-20",
        department="Medicine OPD",
    )
    first_id = repo.insert_notification_log(
        appointment_id=appt_id,
        channel="WhatsApp",
        offset_label="T-2d",
        scheduled_time="2026-12-18T03:30:00+00:00",
    )
    dup_id = repo.insert_notification_log(
        appointment_id=appt_id,
        channel="WhatsApp",
        offset_label="T-2d",
        scheduled_time="2026-12-18T03:30:00+00:00",
    )
    assert first_id is not None
    assert dup_id is None


def test_atomic_claim_and_stuck_sending_recovery(repo):
    cid = repo.create_contact(
        patient_name=None,
        phone_e164="+919876543210",
        preferred_language="English",
        preferred_channel="SMS",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    aid = repo.create_appointment(
        patient_contact_id=cid,
        appointment_date="2026-12-20",
        department="Surgery OPD",
    )
    repo.insert_notification_log(
        appointment_id=aid,
        channel="SMS",
        offset_label="T-1d",
        scheduled_time="2026-12-19T03:30:00+00:00",
    )

    claimed_1 = repo.claim_due_notifications(now_iso="2026-12-19T04:00:00+00:00")
    claimed_2 = repo.claim_due_notifications(now_iso="2026-12-19T04:00:00+00:00")
    assert len(claimed_1) == 1
    assert claimed_1[0]["delivery_status"] == "sending"
    assert len(claimed_2) == 0

    recovered = repo.recover_stuck_sending(cutoff_iso="2099-01-01T00:00:00+00:00")
    assert recovered == 1

    claimed_after = repo.claim_due_notifications(now_iso="2026-12-19T04:00:00+00:00")
    assert len(claimed_after) == 1


def test_delete_patient_cascades_and_fake_provider_never_marks_delivered(repo):
    cid = repo.create_contact(
        patient_name="Meera",
        phone_e164="+919876543210",
        preferred_language="Hindi",
        preferred_channel="WhatsApp",
        consent_given=True,
        consent_text_version=CONSENT_TEXT_VERSION,
    )
    aid = repo.create_appointment(
        patient_contact_id=cid,
        appointment_date="2026-12-25",
        department="Cardiology OPD",
    )
    repo.insert_notification_log(
        appointment_id=aid,
        channel="WhatsApp",
        offset_label="T-0",
        scheduled_time="2026-12-25T03:30:00+00:00",
    )

    assert repo.delete_patient_data(cid) is True
    assert repo.get_contact(cid) is None
    assert repo.list_dashboard_rows() == []

    provider = FakeProvider(mode="accept")
    res = provider.send("+919876543210", "WhatsApp", "Hello")
    assert res.accepted is True
    assert res.delivery_status == "sent"
    assert res.delivery_status != "delivered"


def test_redact_secrets_scrubs_twilio_sid_and_phones():
    raw = "Twilio error for AC1234567890abcdef1234567890abcdef to +919876543210"
    scrubbed = redact_secrets(raw)
    assert "AC1234567890abcdef1234567890abcdef" not in scrubbed
    assert "+919876543210" not in scrubbed
