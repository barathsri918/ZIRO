"""Stage 3: Deterministic appointment reminder scheduler & non-clinical templates.

Privacy rule:
- Messages contain ONLY: greeting, appointment date, department, and
  "bring your discharge documents". Never diagnosis, medicines, or reports.
"""

from datetime import datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo
from pydantic import BaseModel, Field

from agent.notifications.config import NotificationConfig
from agent.notifications.repository import NotificationRepository
from agent.reminder import parse_appointment_date

OFFSET_LABELS = {2: "T-2d", 1: "T-1d", 0: "T-0"}


class ScheduleOutcome(BaseModel):
    """Result of attempting to schedule reminders for an appointment."""

    scheduled: bool
    appointment_id: Optional[int] = None
    created_log_ids: list[int] = Field(default_factory=list)
    skipped_offsets: list[str] = Field(default_factory=list)
    reason: Optional[str] = None


def build_reminder_message(
    *,
    appointment_date: str,
    department: Optional[str],
    language: str = "English",
) -> str:
    """Build a short, strictly non-clinical appointment reminder message."""
    parsed = parse_appointment_date(appointment_date)
    formatted_date = parsed.strftime("%d %b %Y") if parsed else appointment_date.strip()
    dept = department.strip() if department and department.strip() else None

    if language == "Hindi":
        dept_part = f" ({dept})" if dept else ""
        return (
            f"नमस्ते! आपका अपॉइंटमेंट {formatted_date}{dept_part} को है। "
            "कृपया अपने डिस्चार्ज दस्तावेज़ साथ लाएं।"
        )

    dept_part = f" at {dept}" if dept else ""
    return (
        f"Hello! Your appointment is on {formatted_date}{dept_part}. "
        "Please bring your discharge documents."
    )


def _clamp_send_hour(hour: int, quiet_start: int, quiet_end: int) -> int:
    """Ensure scheduled hour stays strictly inside [quiet_start, quiet_end)."""
    if hour < quiet_start:
        return quiet_start
    if hour >= quiet_end:
        return max(quiet_start, quiet_end - 1)
    return hour


def _channels_for_preference(preferred_channel: str) -> list[str]:
    if preferred_channel == "Both":
        return ["WhatsApp", "SMS"]
    if preferred_channel in ("WhatsApp", "SMS"):
        return [preferred_channel]
    return ["WhatsApp"]


def schedule_appointment_reminders(
    repo: NotificationRepository,
    config: NotificationConfig,
    *,
    contact_id: int,
    raw_appointment_date: Optional[str],
    department: Optional[str],
    now_utc: Optional[datetime] = None,
    replace_appointment_id: Optional[int] = None,
) -> ScheduleOutcome:
    """Validate consent & date, then enqueue T-2d/T-1d/T-0 reminder rows in DB."""
    if replace_appointment_id is not None:
        repo.cancel_appointment(replace_appointment_id)

    contact = repo.get_contact(contact_id)
    if not contact:
        return ScheduleOutcome(scheduled=False, reason="Patient contact not found.")
    if not contact["consent_given"] or contact["opted_out_at"] is not None:
        return ScheduleOutcome(
            scheduled=False,
            reason="Patient has not given consent or has opted out.",
        )

    appt_date = parse_appointment_date(raw_appointment_date)
    if appt_date is None:
        return ScheduleOutcome(
            scheduled=False,
            reason="Appointment date is missing or unparseable.",
        )

    tz = ZoneInfo(config.timezone_name)
    now_ref_utc = now_utc or datetime.now(timezone.utc)
    now_local = now_ref_utc.astimezone(tz)

    if appt_date < now_local.date():
        return ScheduleOutcome(
            scheduled=False,
            reason="Appointment date is in the past.",
        )

    send_hour = _clamp_send_hour(config.send_hour_ist, config.quiet_hour_start, config.quiet_hour_end)
    appt_id = repo.create_appointment(
        patient_contact_id=contact_id,
        appointment_date=appt_date.isoformat(),
        department=department.strip() if department and department.strip() else None,
    )

    created_ids: list[int] = []
    skipped_offsets: list[str] = []
    channels = _channels_for_preference(contact["preferred_channel"])

    for offset_days in config.offsets_days:
        offset_label = OFFSET_LABELS.get(offset_days)
        if not offset_label:
            continue

        send_date = appt_date - timedelta(days=offset_days)
        local_dt = datetime.combine(send_date, time(hour=send_hour, minute=0), tzinfo=tz)
        sched_utc = local_dt.astimezone(timezone.utc)

        is_stale = sched_utc <= now_ref_utc
        status = "skipped" if is_stale else "pending"
        reason = "Skipped: scheduled window already passed (no burst send)." if is_stale else None

        for channel in channels:
            log_id = repo.insert_notification_log(
                appointment_id=appt_id,
                channel=channel,
                offset_label=offset_label,
                scheduled_time=sched_utc.isoformat(),
                delivery_status=status,
                last_error=reason,
            )
            if log_id is not None:
                created_ids.append(log_id)
                if is_stale and offset_label not in skipped_offsets:
                    skipped_offsets.append(offset_label)

    return ScheduleOutcome(
        scheduled=True,
        appointment_id=appt_id,
        created_log_ids=created_ids,
        skipped_offsets=skipped_offsets,
    )
