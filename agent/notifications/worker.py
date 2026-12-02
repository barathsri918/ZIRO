"""Stage 4: Database-backed notification worker (python -m agent.notifications.worker).

Why this worker has no in-memory scheduler state:
- All due reminders are claimed atomically from the database (`status='sending'`).
- Crashed workers recover via `recover_stuck_sending()` after a timeout.
- Consent and opt-out are re-checked at send time before any provider call.
"""

import argparse
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from pydantic import BaseModel, Field

from agent.notifications.config import NotificationConfig, load_config, redact_secrets
from agent.notifications.phone import mask_phone
from agent.notifications.providers.base import MessageProvider
from agent.notifications.providers.twilio_provider import TwilioSMS, TwilioWhatsApp
from agent.notifications.repository import NotificationRepository
from agent.notifications.scheduler import build_reminder_message

logger = logging.getLogger("notifications.worker")
MAX_ATTEMPTS = 3


class WorkerBatchResult(BaseModel):
    """Summary of one worker tick."""

    recovered: int = 0
    claimed: int = 0
    sent: int = 0
    cancelled: int = 0
    failed: int = 0
    dry_run_count: int = 0
    batch_halted: bool = False
    halt_reason: Optional[str] = None
    errors: list[str] = Field(default_factory=list)


def _default_provider_factory(channel: str, config: NotificationConfig) -> MessageProvider:
    if channel == "WhatsApp":
        return TwilioWhatsApp(config)
    return TwilioSMS(config)


def process_due_reminders(
    repo: NotificationRepository,
    config: NotificationConfig,
    *,
    provider_factory: Optional[Callable[[str, NotificationConfig], MessageProvider]] = None,
    now_utc: Optional[datetime] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> WorkerBatchResult:
    """Recover stuck rows, atomically claim due rows, and deliver safely."""
    now_ref = now_utc or datetime.now(timezone.utc)
    cutoff_iso = (now_ref - timedelta(seconds=config.sending_timeout_seconds)).isoformat()

    result = WorkerBatchResult()
    result.recovered = repo.recover_stuck_sending(cutoff_iso)

    claimed_rows = repo.claim_due_notifications(now_iso=now_ref.isoformat())
    result.claimed = len(claimed_rows)
    factory = provider_factory or _default_provider_factory

    for row in claimed_rows:
        log_id = int(row["id"])
        ctx = repo.get_log_with_context(log_id)
        if not ctx:
            repo.mark_attempt_result(
                log_id,
                delivery_status="cancelled",
                error="Contact or appointment no longer exists.",
                increment_attempt=False,
            )
            result.cancelled += 1
            continue

        # Re-check consent, opt-out, and appointment status at send time.
        if not ctx["consent_given"] or ctx["opted_out_at"] is not None or ctx["appointment_status"] != "active":
            repo.mark_attempt_result(
                log_id,
                delivery_status="cancelled",
                error="Cancelled at send time: no consent, opted out, or appointment inactive.",
                increment_attempt=False,
            )
            result.cancelled += 1
            continue

        message = build_reminder_message(
            appointment_date=ctx["appointment_date"],
            department=ctx["department"],
            language=ctx["preferred_language"],
        )

        # dry_run logs masked info and sends nothing over the network.
        if config.notify_mode == "dry_run":
            logger.info(
                "DRY_RUN reminder log_id=%s channel=%s to=%s",
                log_id,
                ctx["channel"],
                mask_phone(ctx["phone_e164"]),
            )
            repo.mark_sent(log_id, provider="dry_run", provider_message_id=f"DRYRUN_{log_id}")
            result.dry_run_count += 1
            result.sent += 1
            continue

        provider = factory(ctx["channel"], config)
        attempt = 0
        delivered_to_provider = False

        while attempt < MAX_ATTEMPTS:
            attempt += 1
            send_res = provider.send(
                ctx["phone_e164"],
                ctx["channel"],
                message,
                language=ctx["preferred_language"],
                appointment_date=ctx["appointment_date"],
                department=ctx["department"],
            )

            if send_res.accepted:
                repo.mark_sent(log_id, provider=send_res.provider, provider_message_id=send_res.provider_message_id)
                result.sent += 1
                delivered_to_provider = True
                break

            if send_res.fatal_batch_error:
                safe_err = redact_secrets(send_res.error or "Fatal provider error")
                repo.mark_attempt_result(
                    log_id,
                    delivery_status="failed",
                    provider=send_res.provider,
                    error=safe_err,
                    increment_attempt=True,
                )
                result.failed += 1
                result.batch_halted = True
                result.halt_reason = safe_err
                result.errors.append(safe_err)
                return result

            if not send_res.retryable or attempt >= MAX_ATTEMPTS:
                safe_err = redact_secrets(send_res.error or "Delivery failed")
                repo.mark_attempt_result(
                    log_id,
                    delivery_status="failed",
                    provider=send_res.provider,
                    error=safe_err,
                    increment_attempt=True,
                )
                result.failed += 1
                result.errors.append(safe_err)
                break

            # Transient error: record attempt and back off before retrying.
            repo.mark_attempt_result(
                log_id,
                delivery_status="sending",
                provider=send_res.provider,
                error=send_res.error,
                increment_attempt=True,
            )
            sleep_fn(float(2 ** (attempt - 1)))

        if not delivered_to_provider and result.batch_halted:
            return result

    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Notification delivery worker")
    parser.add_argument("--once", action="store_true", help="Process due reminders once and exit")
    parser.add_argument("--interval", type=int, default=60, help="Polling interval in seconds")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config()
    repo = NotificationRepository(config.database_url, config.data_encryption_key)

    if args.once:
        summary = process_due_reminders(repo, config)
        logger.info("Worker tick complete: %s", summary.model_dump())
        return

    logger.info("Starting notification worker loop (mode=%s, interval=%ss)", config.notify_mode, args.interval)
    while True:
        summary = process_due_reminders(repo, config)
        if summary.batch_halted:
            logger.error("Batch halted due to fatal provider error: %s", summary.halt_reason)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
