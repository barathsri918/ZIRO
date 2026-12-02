"""Stage 4: FastAPI webhook for Twilio status callbacks and inbound STOP opt-outs.

Security rule:
- Every request must pass `X-Twilio-Signature` validation using Twilio's
  RequestValidator and TWILIO_AUTH_TOKEN. Invalid or missing signatures
  return HTTP 403 immediately.
"""

from typing import Optional
from fastapi import FastAPI, HTTPException, Request
from twilio.request_validator import RequestValidator

from agent.notifications.config import NotificationConfig, load_config, redact_secrets
from agent.notifications.phone import validate_and_normalize_phone
from agent.notifications.repository import NotificationRepository

OPT_OUT_KEYWORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}
ALLOWED_STATUS_MAP = {
    "queued": "sent",
    "accepted": "sent",
    "sending": "sent",
    "sent": "sent",
    "delivered": "delivered",
    "read": "read",
    "undelivered": "undelivered",
    "failed": "failed",
}


def _validate_twilio_signature(request: Request, form_dict: dict[str, str], auth_token: str) -> None:
    if not auth_token:
        raise HTTPException(status_code=503, detail="Webhook signature validation not configured.")
    signature = request.headers.get("X-Twilio-Signature", "")
    if not signature:
        raise HTTPException(status_code=403, detail="Missing X-Twilio-Signature header.")

    validator = RequestValidator(auth_token)
    if not validator.validate(str(request.url), form_dict, signature):
        raise HTTPException(status_code=403, detail="Invalid Twilio signature.")


def create_webhook_app(
    *,
    repo: Optional[NotificationRepository] = None,
    config: Optional[NotificationConfig] = None,
) -> FastAPI:
    """Create the FastAPI webhook app (injectable repo/config for testing)."""
    app = FastAPI(title="Discharge Notification Webhooks")
    cfg = config or load_config()
    repository = repo or NotificationRepository(cfg.database_url, cfg.data_encryption_key)

    @app.post("/twilio/status")
    async def twilio_status_callback(request: Request) -> dict[str, object]:
        form = await request.form()
        form_dict = {str(k): str(v) for k, v in form.items()}
        _validate_twilio_signature(request, form_dict, cfg.twilio_auth_token)

        message_sid = form_dict.get("MessageSid", "").strip()
        raw_status = form_dict.get("MessageStatus", "").strip().lower()
        mapped_status = ALLOWED_STATUS_MAP.get(raw_status)

        if not message_sid or not mapped_status:
            raise HTTPException(status_code=400, detail="Missing or unsupported MessageSid/MessageStatus.")

        err_code = form_dict.get("ErrorCode", "").strip()
        err_msg = form_dict.get("ErrorMessage", "").strip()
        err_text = redact_secrets(f"Code {err_code}: {err_msg}".strip(": ")) if (err_code or err_msg) else None

        updated = repository.update_delivery_status_by_provider_id(
            message_sid, mapped_status, error=err_text
        )
        return {"ok": True, "updated": updated, "status": mapped_status}

    @app.post("/twilio/inbound")
    async def twilio_inbound_message(request: Request) -> dict[str, object]:
        form = await request.form()
        form_dict = {str(k): str(v) for k, v in form.items()}
        _validate_twilio_signature(request, form_dict, cfg.twilio_auth_token)

        raw_from = form_dict.get("From", "").strip()
        body = form_dict.get("Body", "").strip().upper()
        first_word = body.split()[0] if body else ""

        if first_word in OPT_OUT_KEYWORDS and raw_from:
            phone_e164 = validate_and_normalize_phone(raw_from)
            cancelled = repository.record_opt_out_by_phone(phone_e164)
            return {"ok": True, "opted_out": True, "cancelled_pending": cancelled}

        return {"ok": True, "opted_out": False, "cancelled_pending": 0}

    return app
