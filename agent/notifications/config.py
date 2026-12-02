"""Configuration and secret redaction for the notifications subsystem."""

import os
import re
from dataclasses import dataclass
from typing import Literal
from dotenv import load_dotenv

NotifyMode = Literal["dry_run", "sandbox", "live"]

CONSENT_TEXT_V1 = (
    "I consent to receive automated appointment reminder messages (WhatsApp/SMS) "
    "containing only my appointment date, department, and a reminder to bring my "
    "discharge documents. I can reply STOP or opt out at any time."
)
CONSENT_TEXT_VERSION = "v1-2026-12"

_TWILIO_SID_RE = re.compile(r"\b(?:AC|SK|SM|MM)[0-9a-fA-F]{32}\b")
_PHONE_RE = re.compile(r"\+\d{7,15}\b")


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub Twilio SIDs, auth tokens, and phone numbers from error/log text."""
    if not text:
        return ""
    cleaned = _TWILIO_SID_RE.sub("[REDACTED_SID]", text)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)

    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, "[REDACTED]")

    for env_key in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "DATA_ENCRYPTION_KEY", "DASHBOARD_PASSWORD"):
        val = os.getenv(env_key, "").strip()
        if val and len(val) >= 6:
            cleaned = cleaned.replace(val, "[REDACTED]")

    return cleaned


@dataclass(frozen=True)
class NotificationConfig:
    """Runtime settings loaded from environment variables."""

    notify_mode: NotifyMode
    database_url: str
    data_encryption_key: str
    dashboard_password: str
    test_number_allowlist: tuple[str, ...]
    retention_days: int
    offsets_days: tuple[int, ...]
    send_hour_ist: int
    timezone_name: str
    quiet_hour_start: int
    quiet_hour_end: int
    sending_timeout_seconds: int
    twilio_account_sid: str
    twilio_auth_token: str
    twilio_whatsapp_from: str
    twilio_sms_from: str
    twilio_wa_template_en: str
    twilio_wa_template_hi: str
    twilio_status_callback_url: str


def load_config() -> NotificationConfig:
    """Load notification configuration from environment variables."""
    load_dotenv()

    raw_mode = os.getenv("NOTIFY_MODE", "dry_run").strip().lower()
    if raw_mode not in ("dry_run", "sandbox", "live"):
        raw_mode = "dry_run"

    allowlist_raw = os.getenv("TEST_NUMBER_ALLOWLIST", "")
    allowlist = tuple(n.strip() for n in allowlist_raw.split(",") if n.strip())

    offsets_raw = os.getenv("REMINDER_OFFSETS_DAYS", "2,1,0")
    offsets = tuple(int(x.strip()) for x in offsets_raw.split(",") if x.strip())

    return NotificationConfig(
        notify_mode=raw_mode,  # type: ignore[arg-type]
        database_url=os.getenv("DATABASE_URL", "sqlite:///notifications.db").strip(),
        data_encryption_key=os.getenv("DATA_ENCRYPTION_KEY", "").strip(),
        dashboard_password=os.getenv("DASHBOARD_PASSWORD", "").strip(),
        test_number_allowlist=allowlist,
        retention_days=int(os.getenv("RETENTION_DAYS", "90")),
        offsets_days=offsets,
        send_hour_ist=int(os.getenv("REMINDER_SEND_HOUR", "9")),
        timezone_name=os.getenv("REMINDER_TIMEZONE", "Asia/Kolkata").strip(),
        quiet_hour_start=int(os.getenv("QUIET_HOUR_START", "8")),
        quiet_hour_end=int(os.getenv("QUIET_HOUR_END", "20")),
        sending_timeout_seconds=int(os.getenv("SENDING_TIMEOUT_SECONDS", "300")),
        twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
        twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
        twilio_whatsapp_from=os.getenv("TWILIO_WHATSAPP_FROM", "").strip(),
        twilio_sms_from=os.getenv("TWILIO_SMS_FROM", "").strip(),
        twilio_wa_template_en=os.getenv("TWILIO_WA_TEMPLATE_EN", "").strip(),
        twilio_wa_template_hi=os.getenv("TWILIO_WA_TEMPLATE_HI", "").strip(),
        twilio_status_callback_url=os.getenv("TWILIO_STATUS_CALLBACK_URL", "").strip(),
    )
