"""Tests for sharing the exact generated Care Card PDF via WhatsApp and SMS."""

from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
import pytest

from agent.diet import DietAndRedFlags
from agent.explain import MedicineExplanation, PlainLanguageExplanation
from agent.render_pdf import render_care_card_pdf
from agent.schedule import build_schedule
from agent.schemas import Document, Medicine
from agent.share import TemporaryPDFStore, create_share_app, share_care_card
from agent.validate import validate_document


def _sample_pdf_bytes() -> bytes:
    src = "Tab Paracetamol 500 mg BD PC"
    doc = Document(
        diagnosis="Viral Fever",
        medicines=[
            Medicine(
                name="Tab Paracetamol",
                dose="500 mg",
                frequency_as_written="BD",
                meal_timing="PC",
                source_quote="Tab Paracetamol 500 mg BD PC",
            )
        ],
    )
    val = validate_document(doc, src)
    sched = build_schedule(val)
    exp = PlainLanguageExplanation(
        language="English",
        diagnosis_plain="You had a viral fever.",
        medicine_purposes=[MedicineExplanation(name="Tab Paracetamol", purpose="For fever.")],
    )
    diet = DietAndRedFlags(dos=["Drink plenty of water"], donts=["Avoid oily food"])
    return render_care_card_pdf(
        doc=doc, validation=val, schedule=sched, explanation=exp, diet_red_flags=diet
    )


def test_whatsapp_sending_with_mocked_twilio_and_identical_pdf():
    downloaded_pdf = _sample_pdf_bytes()
    store = TemporaryPDFStore(ttl_seconds=300)
    app = create_share_app(store)
    client_http = TestClient(app)

    mock_twilio = MagicMock()
    mock_twilio.messages.create.return_value = MagicMock(
        sid="SM11111111111111111111111111111111",
        status="queued",
    )

    env = {
        "TWILIO_ACCOUNT_SID": "AC11111111111111111111111111111111",
        "TWILIO_AUTH_TOKEN": "dummy_auth_token",
        "TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886",
        "PUBLIC_BASE_URL": "https://example.ngrok-free.app",
    }
    with patch.dict("os.environ", env):
        res = share_care_card(
            pdf_bytes=downloaded_pdf,
            raw_phone="+91 98765 43210",
            channel="WhatsApp",
            consent_given=True,
            store=store,
            twilio_client=mock_twilio,
        )

    assert res.success is True
    assert res.message_sid == "SM11111111111111111111111111111111"
    assert res.twilio_status == "queued"

    call_kwargs = mock_twilio.messages.create.call_args.kwargs
    assert call_kwargs["from_"] == "whatsapp:+14155238886"
    assert call_kwargs["to"] == "whatsapp:+919876543210"
    media_url = call_kwargs["media_url"][0]
    assert media_url.startswith("https://example.ngrok-free.app/care-card/")

    # Fetch from the temporary endpoint and confirm byte-for-byte identity.
    token = media_url.rsplit("/", 1)[-1]
    http_resp = client_http.get(f"/care-card/{token}")
    assert http_resp.status_code == 200
    assert http_resp.headers["content-type"] == "application/pdf"
    assert http_resp.content == downloaded_pdf


def test_sms_secure_temporary_link_and_expiry():
    downloaded_pdf = _sample_pdf_bytes()
    store = TemporaryPDFStore(ttl_seconds=60)
    app = create_share_app(store)
    client_http = TestClient(app)

    mock_twilio = MagicMock()
    mock_twilio.messages.create.return_value = MagicMock(
        sid="SM22222222222222222222222222222222",
        status="sent",
    )

    env = {
        "TWILIO_ACCOUNT_SID": "AC11111111111111111111111111111111",
        "TWILIO_AUTH_TOKEN": "dummy_auth_token",
        "TWILIO_SMS_FROM": "+15005550006",
        "PUBLIC_BASE_URL": "https://example.ngrok-free.app",
    }
    with patch.dict("os.environ", env):
        res = share_care_card(
            pdf_bytes=downloaded_pdf,
            raw_phone="+919876543210",
            channel="SMS",
            consent_given=True,
            store=store,
            twilio_client=mock_twilio,
        )

    assert res.success is True
    call_kwargs = mock_twilio.messages.create.call_args.kwargs
    assert call_kwargs["to"] == "+919876543210"
    assert res.temporary_url in call_kwargs["body"]
    assert "D:\\" not in call_kwargs["body"]

    token = res.temporary_url.rsplit("/", 1)[-1]
    assert client_http.get(f"/care-card/{token}").content == downloaded_pdf
    assert client_http.get("/care-card/nonexistent-token").status_code == 404
    assert store.get(token, now=9999999999.0) is None


def test_missing_phone_and_missing_consent_rejected():
    pdf_bytes = _sample_pdf_bytes()
    mock_twilio = MagicMock()

    with pytest.raises(ValueError, match="consent"):
        share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="WhatsApp",
            consent_given=False,
            public_base_url="https://example.ngrok-free.app",
            twilio_client=mock_twilio,
        )

    with pytest.raises(ValueError, match="required"):
        share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="",
            channel="SMS",
            consent_given=True,
            public_base_url="https://example.ngrok-free.app",
            twilio_client=mock_twilio,
        )

    assert mock_twilio.messages.create.call_count == 0


def test_missing_or_unverified_followup_date_and_copyable_reminders():
    from agent.reminder import generate_follow_up_reminder

    r_missing = generate_follow_up_reminder(
        follow_up_date=None,
        follow_up_department="Medicine OPD",
        language="English",
    )
    assert r_missing.generated is False
    assert r_missing.reminder_text is None

    r_unverified = generate_follow_up_reminder(
        follow_up_date="25-12-2026",
        follow_up_department="Medicine OPD",
        language="English",
        source_text="Patient discharged. No follow-up date mentioned.",
    )
    assert r_unverified.generated is False
    assert r_unverified.reminder_text is None

    r_en = generate_follow_up_reminder(
        follow_up_date="25-12-2026",
        follow_up_department="Medicine OPD",
        language="English",
        source_text="Follow up on 25-12-2026 in Medicine OPD.",
    )
    assert r_en.generated is True
    assert "25 Dec 2026" in (r_en.reminder_text or "")

    r_hi = generate_follow_up_reminder(
        follow_up_date="25-12-2026",
        follow_up_department="Medicine OPD",
        language="Hindi",
        source_text="Follow up on 25-12-2026 in Medicine OPD.",
    )
    assert r_hi.generated is True
    assert "25 Dec 2026" in (r_hi.reminder_text or "")


def test_missing_credentials_and_sandbox_failure_return_safe_error():
    from twilio.base.exceptions import TwilioRestException

    pdf_bytes = _sample_pdf_bytes()

    with patch.dict("os.environ", {"PUBLIC_BASE_URL": "", "TWILIO_ACCOUNT_SID": "", "TWILIO_AUTH_TOKEN": ""}):
        res_no_url = share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="WhatsApp",
            consent_given=True,
        )
        assert res_no_url.success is False
        assert "PUBLIC_BASE_URL" in (res_no_url.error or "")

    with patch.dict(
        "os.environ",
        {"PUBLIC_BASE_URL": "https://example.ngrok-free.app", "TWILIO_ACCOUNT_SID": "", "TWILIO_AUTH_TOKEN": ""},
    ):
        res_no_creds = share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="SMS",
            consent_given=True,
        )
        assert res_no_creds.success is False
        assert "Twilio credentials" in (res_no_creds.error or "")

    mock_twilio = MagicMock()
    mock_twilio.messages.create.side_effect = TwilioRestException(
        status=400,
        uri="/Messages.json",
        msg="Outside allowed window",
        code=63016,
    )
    with patch.dict(
        "os.environ",
        {
            "PUBLIC_BASE_URL": "https://example.ngrok-free.app",
            "TWILIO_ACCOUNT_SID": "AC11111111111111111111111111111111",
            "TWILIO_AUTH_TOKEN": "dummy_token",
            "TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886",
        },
    ):
        res_sandbox = share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="WhatsApp",
            consent_given=True,
            twilio_client=mock_twilio,
        )
        assert res_sandbox.success is False
        assert "63016" in (res_sandbox.error or "")


def test_temporary_store_ttl_cleanup_and_preview_with_reminder():
    from agent.share import preview_share_message

    store = TemporaryPDFStore(ttl_seconds=60)
    tok = store.put(b"%PDF-1.4 fake", now=1000.0)
    assert store.active_count(now=1030.0) == 1
    assert store.cleanup_expired(now=1061.0) == 1
    assert store.active_count(now=1061.0) == 0
    assert store.get(tok, now=1061.0) is None

    wa_prev = preview_share_message(channel="WhatsApp", reminder_text="Reminder: Visit on 25 Dec 2026.")
    assert "attached" in wa_prev
    assert "25 Dec 2026" in wa_prev

    sms_prev = preview_share_message(channel="SMS", reminder_text=None)
    assert "<temporary-secure-link>" in sms_prev


def test_normalize_whatsapp_from_and_text_only_send():
    from agent.share import (
        build_whatsapp_me_link,
        fetch_share_delivery_status,
        normalize_whatsapp_from,
    )

    assert normalize_whatsapp_from("whatsapp:+1 737 250 8034") == "whatsapp:+17372508034"
    assert normalize_whatsapp_from("+1-415-523-8886") == "whatsapp:+14155238886"
    with pytest.raises(ValueError, match="TWILIO_WHATSAPP_FROM"):
        normalize_whatsapp_from("   ")
    with pytest.raises(ValueError, match="E.164"):
        normalize_whatsapp_from("whatsapp:invalid")

    mock_twilio = MagicMock()
    mock_twilio.messages.create.return_value = MagicMock(
        sid="SM33333333333333333333333333333333",
        status="queued",
    )

    # Text-only WhatsApp works without PUBLIC_BASE_URL and normalizes TWILIO_WHATSAPP_FROM spaces.
    env = {
        "TWILIO_ACCOUNT_SID": "AC11111111111111111111111111111111",
        "TWILIO_AUTH_TOKEN": "dummy_auth_token",
        "TWILIO_WHATSAPP_FROM": "whatsapp:+1 737 250 8034",
        "PUBLIC_BASE_URL": "",
    }
    with patch.dict("os.environ", env):
        res = share_care_card(
            pdf_bytes=b"",
            raw_phone="9876543210",
            channel="WhatsApp",
            consent_given=True,
            reminder_text="Follow up on 25 Dec 2026 at Medicine OPD.",
            twilio_client=mock_twilio,
            attach_pdf=False,
        )

    assert res.success is True
    assert res.recipient_e164 == "+919876543210"
    assert res.temporary_url is None
    call_kwargs = mock_twilio.messages.create.call_args.kwargs
    assert call_kwargs["from_"] == "whatsapp:+17372508034"
    assert call_kwargs["to"] == "whatsapp:+919876543210"
    assert "media_url" not in call_kwargs
    assert "25 Dec 2026" in call_kwargs["body"]

    # Delivery status check maps async Twilio failures cleanly.
    mock_twilio.messages.return_value.fetch.return_value = MagicMock(
        status="failed",
        error_code=63015,
        error_message="Channel Sandbox error",
    )
    status, err = fetch_share_delivery_status(
        "SM33333333333333333333333333333333",
        twilio_client=mock_twilio,
    )
    assert status == "failed"
    assert err is not None and "63015" in err

    wa_url = build_whatsapp_me_link("+91 98765 43210", "Hello Doctor")
    assert wa_url == "https://wa.me/919876543210?text=Hello%20Doctor"


def test_trial_account_media_url_fallback_and_ansi_cleanup():
    from twilio.base.exceptions import TwilioRestException

    pdf_bytes = _sample_pdf_bytes()
    store = TemporaryPDFStore(ttl_seconds=300)

    # Case 1: First call (with media_url) hits trial parameter restriction; retry without media_url succeeds.
    mock_twilio = MagicMock()
    mock_twilio.messages.create.side_effect = [
        TwilioRestException(
            status=400,
            uri="/Messages.json",
            msg="\x1b[31m\x1b[49mHTTP Error\x1b[0m: Invalid or disallowed parameters provided - trial accounts have limited parameter access",
            code=0,
        ),
        MagicMock(sid="SM44444444444444444444444444444444", status="queued"),
    ]
    env = {
        "TWILIO_ACCOUNT_SID": "AC11111111111111111111111111111111",
        "TWILIO_AUTH_TOKEN": "dummy_auth_token",
        "TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886",
        "PUBLIC_BASE_URL": "https://example.ngrok-free.app",
    }
    with patch.dict("os.environ", env):
        res = share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="WhatsApp",
            consent_given=True,
            store=store,
            twilio_client=mock_twilio,
            attach_pdf=True,
        )

    assert res.success is True
    assert mock_twilio.messages.create.call_count == 2
    retry_kwargs = mock_twilio.messages.create.call_args_list[1].kwargs
    assert "media_url" not in retry_kwargs
    assert res.temporary_url in retry_kwargs["body"]

    # Case 2: Both calls fail -> clean friendly message without ANSI codes.
    mock_twilio_fail = MagicMock()
    mock_twilio_fail.messages.create.side_effect = TwilioRestException(
        status=400,
        uri="/Messages.json",
        msg="\x1b[31m\x1b[49mHTTP Error\x1b[0m: trial accounts have limited parameter access",
        code=0,
    )
    with patch.dict("os.environ", env):
        res_fail = share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="WhatsApp",
            consent_given=True,
            store=store,
            twilio_client=mock_twilio_fail,
            attach_pdf=False,
        )

    assert res_fail.success is False
    assert "\x1b[" not in (res_fail.error or "")
    assert "Twilio Trial restriction" in (res_fail.error or "")


def test_whatsapp_21654_content_sid_error_and_template_fallback():
    from twilio.base.exceptions import TwilioRestException

    pdf_bytes = _sample_pdf_bytes()
    store = TemporaryPDFStore(ttl_seconds=300)

    # Without TWILIO_WHATSAPP_TEMPLATE_SID -> returns clear 21654 guidance.
    mock_no_tpl = MagicMock()
    mock_no_tpl.messages.create.side_effect = TwilioRestException(
        status=400,
        uri="/Messages.json",
        msg="Unable to create record: ContentSid Required",
        code=21654,
    )
    env_no_tpl = {
        "TWILIO_ACCOUNT_SID": "AC11111111111111111111111111111111",
        "TWILIO_AUTH_TOKEN": "dummy_auth_token",
        "TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886",
        "PUBLIC_BASE_URL": "https://example.ngrok-free.app",
    }
    with patch.dict("os.environ", env_no_tpl):
        res_err = share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="WhatsApp",
            consent_given=True,
            store=store,
            twilio_client=mock_no_tpl,
        )
    assert res_err.success is False
    assert "21654" in (res_err.error or "")
    assert "TWILIO_WHATSAPP_TEMPLATE_SID" in (res_err.error or "")

    # With TWILIO_WHATSAPP_TEMPLATE_SID -> automatically retries with content_sid.
    mock_with_tpl = MagicMock()
    mock_with_tpl.messages.create.side_effect = [
        TwilioRestException(
            status=400,
            uri="/Messages.json",
            msg="Unable to create record: ContentSid Required",
            code=21654,
        ),
        MagicMock(sid="SM55555555555555555555555555555555", status="queued"),
    ]
    env_with_tpl = {
        **env_no_tpl,
        "TWILIO_WHATSAPP_TEMPLATE_SID": "HX1234567890abcdef1234567890abcdef",
    }
    with patch.dict("os.environ", env_with_tpl):
        res_ok = share_care_card(
            pdf_bytes=pdf_bytes,
            raw_phone="+919876543210",
            channel="WhatsApp",
            consent_given=True,
            store=store,
            twilio_client=mock_with_tpl,
        )
    assert res_ok.success is True
    retry_kwargs = mock_with_tpl.messages.create.call_args_list[1].kwargs
    assert retry_kwargs["content_sid"] == "HX1234567890abcdef1234567890abcdef"
