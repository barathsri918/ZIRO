"""Stage 5: Dashboard authorization, masked view formatting, retry/cancel, and test send."""

import hmac
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from agent.notifications.config import NotificationConfig, redact_secrets
from agent.notifications.phone import mask_phone, validate_and_normalize_phone
from agent.notifications.providers.base import MessageProvider, ProviderResult
from agent.notifications.providers.twilio_provider import TwilioSMS, TwilioWhatsApp
from agent.notifications.repository import NotificationRepository
from agent.notifications.scheduler import build_reminder_message


def verify_dashboard_password(configured_password: str, submitted_password: str) -> tuple[bool, str]:
    """Constant-time password check; fails closed when DASHBOARD_PASSWORD is unset."""
    if not configured_password:
        return False, "Dashboard disabled: set DASHBOARD_PASSWORD in your environment to view patient notifications."
    if not submitted_password:
        return False, "Enter the dashboard password to continue."
    if hmac.compare_digest(configured_password.encode("utf-8"), submitted_password.encode("utf-8")):
        return True, "Authenticated."
    return False, "Incorrect password."


def get_masked_dashboard_rows(repo: NotificationRepository) -> list[dict[str, object]]:
    """Return dashboard rows with phone numbers masked and errors redacted."""
    rows = repo.list_dashboard_rows()
    masked_rows: list[dict[str, object]] = []
    for r in rows:
        masked_rows.append(
            {
                "log_id": r["id"],
                "contact_id": r["contact_id"],
                "patient_name": r["patient_name"] or "—",
                "phone_masked": mask_phone(r["phone_e164"]),
                "appointment_date": r["appointment_date"],
                "department": r["department"] or "—",
                "channel": r["channel"],
                "offset_label": r["offset_label"],
                "consent_status": (
                    "Opted out"
                    if r["opted_out_at"]
                    else ("Consented" if r["consent_given"] else "No consent")
                ),
                "delivery_status": r["delivery_status"],
                "attempt_count": r["attempt_count"],
                "last_error": redact_secrets(r["last_error"] or ""),
                "can_retry": r["delivery_status"] == "failed" and int(r["attempt_count"]) < 3,
                "can_cancel": r["delivery_status"] == "pending",
            }
        )
    return masked_rows


def retry_failed_notification(repo: NotificationRepository, log_id: int) -> bool:
    """Re-queue an eligible failed notification (failed and attempt_count < 3)."""
    ctx = repo.get_log_with_context(log_id)
    if not ctx:
        return False
    if ctx["delivery_status"] != "failed" or int(ctx["attempt_count"]) >= 3:
        return False
    repo.mark_attempt_result(
        log_id,
        delivery_status="pending",
        error=None,
        increment_attempt=False,
    )
    return True


def cancel_pending_notification(repo: NotificationRepository, log_id: int) -> bool:
    """Cancel a pending notification."""
    ctx = repo.get_log_with_context(log_id)
    if not ctx or ctx["delivery_status"] != "pending":
        return False
    repo.mark_attempt_result(
        log_id,
        delivery_status="cancelled",
        error="Cancelled from dashboard.",
        increment_attempt=False,
    )
    return True


def send_test_message(
    config: NotificationConfig,
    *,
    raw_phone: str,
    channel: str,
    language: str,
    confirmed: bool,
    provider_factory: Optional[Callable[[str, NotificationConfig], MessageProvider]] = None,
) -> ProviderResult:
    """Send a test reminder only when confirmed, allowlisted, and NOTIFY_MODE is sandbox/live."""
    if not confirmed:
        raise ValueError("Please confirm before sending a test message.")
    if config.notify_mode not in ("sandbox", "live"):
        raise ValueError("Test messages are only allowed when NOTIFY_MODE is 'sandbox' or 'live'.")

    phone_e164 = validate_and_normalize_phone(raw_phone)
    allowlist_normalized = set()
    for entry in config.test_number_allowlist:
        try:
            allowlist_normalized.add(validate_and_normalize_phone(entry))
        except ValueError:
            continue

    if phone_e164 not in allowlist_normalized:
        raise ValueError("Recipient number is not in TEST_NUMBER_ALLOWLIST.")

    msg = build_reminder_message(
        appointment_date=datetime.now(timezone.utc).date().isoformat(),
        department="Test Clinic",
        language=language,
    )

    if provider_factory is not None:
        provider = provider_factory(channel, config)
    elif channel == "WhatsApp":
        provider = TwilioWhatsApp(config)
    else:
        provider = TwilioSMS(config)

    return provider.send(phone_e164, channel, msg, language=language, department="Test Clinic")


def run_retention_purge(repo: NotificationRepository, retention_days: int) -> int:
    """Delete appointments and logs older than `retention_days`."""
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=retention_days)).isoformat()
    return repo.purge_expired_data(cutoff)
