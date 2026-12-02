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
