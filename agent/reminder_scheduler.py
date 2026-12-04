"""Automated text-only WhatsApp follow-up reminder scheduler.

Why this module is isolated from agent/share.py:
- Shares no PDF bytes, temporary download links, or FastAPI routes.
- Persists only minimal scheduling metadata in SQLite (never diagnosis,
  medications, allergies, or discharge summary text).
- Uses APScheduler in Asia/Kolkata timezone and reloads pending jobs from
  SQLite across application restarts.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Literal, Optional
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from dotenv import load_dotenv
from pydantic import BaseModel
from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client

from agent.reminder import generate_follow_up_reminder, parse_appointment_date
from agent.share import (
    format_twilio_error,
    normalize_whatsapp_from,
    redact_secrets,
    validate_phone_e164,
)

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_REMINDER_DB_PATH = "data/follow_up_reminders.db"

REMINDER_TIMING_OPTIONS: dict[str, tuple[int, time]] = {
    "24 hours before": (-1, time(9, 0)),
    "6 hours before": (0, time(3, 0)),
    "1 day before at 9:00 AM": (-1, time(9, 0)),
    "2 days before at 9:00 AM": (-2, time(9, 0)),
    "Same day at 7:00 AM": (0, time(7, 0)),
}
DEFAULT_TIMING_OPTION = "1 day before at 9:00 AM"
DEFAULT_PATIENT_REMINDER_TIMINGS = ["24 hours before", "6 hours before"]

ReminderStatus = Literal["pending", "sending", "sent", "delivered", "failed"]
ReminderChannel = Literal["whatsapp", "sms"]
REMINDER_CHANNELS: tuple[ReminderChannel, ...] = ("whatsapp", "sms")
DEFAULT_PATIENT_REMINDER_CHANNELS: list[ReminderChannel] = ["whatsapp"]


class PatientContact(BaseModel):
    """Persistent patient contact details for automated follow-up reminders."""

    id: str
    patient_name: str
    phone_e164: str
    reminder_timings: list[str]
    reminder_channels: list[ReminderChannel] = ["whatsapp"]
    consent_given: bool
    created_at: str
    updated_at: str


class ReminderRecord(BaseModel):
    """Persistent follow-up reminder record (no clinical/medical details)."""

    id: str
    phone_e164: str
    appointment_date: str
    scheduled_at: str
    language: Literal["English", "Hindi"]
    department: Optional[str] = None
    channel: ReminderChannel = "whatsapp"
    status: ReminderStatus
    twilio_message_sid: Optional[str] = None
    created_at: str
    failure_reason: Optional[str] = None


def mask_phone(phone_e164: str) -> str:
    """Return a masked phone number safe for logs and UI summaries."""
    cleaned = (phone_e164 or "").strip()
    if len(cleaned) <= 6:
        return "***"
    return f"{cleaned[:3]}{'*' * (len(cleaned) - 7)}{cleaned[-4:]}"


def compute_scheduled_datetime(
    appointment_date: date,
    timing_option: str = DEFAULT_TIMING_OPTION,
) -> datetime:
    """Compute timezone-aware Asia/Kolkata reminder execution datetime."""
    if timing_option not in REMINDER_TIMING_OPTIONS:
        valid = ", ".join(REMINDER_TIMING_OPTIONS.keys())
        raise ValueError(f"Unsupported reminder timing '{timing_option}'. Choose one of: {valid}")
    day_offset, run_time = REMINDER_TIMING_OPTIONS[timing_option]
    target_date = appointment_date + timedelta(days=day_offset)
    return datetime.combine(target_date, run_time, tzinfo=IST)


class ReminderRepository:
    """Thread-safe SQLite repository for follow-up reminders."""

    def __init__(self, db_path: str | Path = DEFAULT_REMINDER_DB_PATH) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS follow_up_reminders (
                    id TEXT PRIMARY KEY,
                    phone_e164 TEXT NOT NULL,
                    appointment_date TEXT NOT NULL,
                    scheduled_at TEXT NOT NULL,
                    language TEXT NOT NULL,
                    department TEXT,
                    channel TEXT NOT NULL DEFAULT 'whatsapp',
                    status TEXT NOT NULL CHECK (status IN ('pending', 'sending', 'sent', 'delivered', 'failed')),
                    twilio_message_sid TEXT,
                    created_at TEXT NOT NULL,
                    failure_reason TEXT
                )
                """
            )
            rem_cols = {row[1] for row in conn.execute("PRAGMA table_info(follow_up_reminders)").fetchall()}
            if "channel" not in rem_cols:
                conn.execute(
                    "ALTER TABLE follow_up_reminders ADD COLUMN channel TEXT NOT NULL DEFAULT 'whatsapp'"
                )
            idx_cols = conn.execute("PRAGMA index_info(idx_unique_active_reminder)").fetchall()
            if idx_cols and len(idx_cols) < 4:
                conn.execute("DROP INDEX IF EXISTS idx_unique_active_reminder")
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_active_reminder
                ON follow_up_reminders (phone_e164, appointment_date, scheduled_at, channel)
                WHERE status IN ('pending', 'sending')
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS patient_contacts (
                    id TEXT PRIMARY KEY,
                    patient_name TEXT NOT NULL,
                    phone_e164 TEXT NOT NULL UNIQUE,
                    reminder_timings TEXT NOT NULL,
                    reminder_channels TEXT NOT NULL DEFAULT '["whatsapp"]',
                    consent_given INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            pc_cols = {row[1] for row in conn.execute("PRAGMA table_info(patient_contacts)").fetchall()}
            if "reminder_channels" not in pc_cols:
                conn.execute(
                    "ALTER TABLE patient_contacts ADD COLUMN reminder_channels TEXT NOT NULL DEFAULT '[\"whatsapp\"]'"
                )
            conn.commit()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ReminderRecord:
        return ReminderRecord(
            id=row["id"],
            phone_e164=row["phone_e164"],
            appointment_date=row["appointment_date"],
            scheduled_at=row["scheduled_at"],
            language=row["language"],
            department=row["department"],
            channel=row["channel"] if "channel" in row.keys() and row["channel"] else "whatsapp",
            status=row["status"],
            twilio_message_sid=row["twilio_message_sid"],
            created_at=row["created_at"],
            failure_reason=row["failure_reason"],
        )

    def create_pending(
        self,
        *,
        phone_e164: str,
        appointment_date: str,
        scheduled_at: str,
        language: Literal["English", "Hindi"],
        department: Optional[str],
        created_at: str,
        channel: ReminderChannel = "whatsapp",
    ) -> ReminderRecord:
        """Insert a new pending reminder or raise ValueError if an active duplicate exists."""
        record = ReminderRecord(
            id=uuid.uuid4().hex,
            phone_e164=phone_e164,
            appointment_date=appointment_date,
            scheduled_at=scheduled_at,
            language=language,
            department=department,
            channel=channel,
            status="pending",
            twilio_message_sid=None,
            created_at=created_at,
            failure_reason=None,
        )
        with self._lock, self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO follow_up_reminders (
                        id, phone_e164, appointment_date, scheduled_at,
                        language, department, channel, status, twilio_message_sid,
                        created_at, failure_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.id,
                        record.phone_e164,
                        record.appointment_date,
                        record.scheduled_at,
                        record.language,
                        record.department,
                        record.channel,
                        record.status,
                        record.twilio_message_sid,
                        record.created_at,
                        record.failure_reason,
                    ),
                )
                conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"An active {channel.upper()} follow-up reminder is already scheduled for this patient and appointment date."
                ) from exc
        return record

    def get(self, reminder_id: str) -> Optional[ReminderRecord]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM follow_up_reminders WHERE id = ?",
                (reminder_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_pending(self) -> list[ReminderRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM follow_up_reminders WHERE status = 'pending' ORDER BY scheduled_at ASC"
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def list_recent(self, limit: int = 20) -> list[ReminderRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM follow_up_reminders ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def get_by_patient_and_date(
        self, phone_e164: str, appointment_date: str
    ) -> Optional[ReminderRecord]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM follow_up_reminders
                WHERE phone_e164 = ? AND appointment_date = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (phone_e164, appointment_date),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def claim_for_sending(self, reminder_id: str) -> Optional[ReminderRecord]:
        """Atomically transition pending -> sending so duplicate sends cannot occur."""
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE follow_up_reminders
                SET status = 'sending'
                WHERE id = ? AND status = 'pending'
                """,
                (reminder_id,),
            )
            conn.commit()
            if cur.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT * FROM follow_up_reminders WHERE id = ?",
                (reminder_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_for_appointment(
        self,
        phone_e164: str,
        appointment_date: str,
    ) -> list[ReminderRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM follow_up_reminders
                WHERE phone_e164 = ? AND appointment_date = ?
                ORDER BY scheduled_at ASC
                """,
                (phone_e164, appointment_date),
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    @staticmethod
    def _row_to_patient_contact(row: sqlite3.Row) -> PatientContact:
        timings = json.loads(row["reminder_timings"])
        channels = (
            json.loads(row["reminder_channels"])
            if "reminder_channels" in row.keys() and row["reminder_channels"]
            else list(DEFAULT_PATIENT_REMINDER_CHANNELS)
        )
        return PatientContact(
            id=row["id"],
            patient_name=row["patient_name"],
            phone_e164=row["phone_e164"],
            reminder_timings=timings,
            reminder_channels=channels,
            consent_given=bool(row["consent_given"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def save_patient_contact(
        self,
        *,
        patient_name: str,
        phone_e164: str,
        reminder_timings: list[str],
        reminder_channels: list[ReminderChannel],
        consent_given: bool,
        now_iso: str,
    ) -> PatientContact:
        """Insert or update patient contact details keyed by phone_e164."""
        timings_json = json.dumps(reminder_timings)
        channels_json = json.dumps(reminder_channels)
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id, created_at FROM patient_contacts WHERE phone_e164 = ?",
                (phone_e164,),
            ).fetchone()
            if existing is not None:
                contact_id = existing["id"]
                created_at = existing["created_at"]
                conn.execute(
                    """
                    UPDATE patient_contacts
                    SET patient_name = ?, reminder_timings = ?, reminder_channels = ?, consent_given = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (patient_name, timings_json, channels_json, int(consent_given), now_iso, contact_id),
                )
            else:
                contact_id = uuid.uuid4().hex
                created_at = now_iso
                conn.execute(
                    """
                    INSERT INTO patient_contacts (
                        id, patient_name, phone_e164, reminder_timings, reminder_channels,
                        consent_given, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        contact_id,
                        patient_name,
                        phone_e164,
                        timings_json,
                        channels_json,
                        int(consent_given),
                        created_at,
                        now_iso,
                    ),
                )
            conn.commit()
        return PatientContact(
            id=contact_id,
            patient_name=patient_name,
            phone_e164=phone_e164,
            reminder_timings=list(reminder_timings),
            reminder_channels=list(reminder_channels),
            consent_given=consent_given,
            created_at=created_at,
            updated_at=now_iso,
        )

    def get_latest_patient_contact(self) -> Optional[PatientContact]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM patient_contacts ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        return self._row_to_patient_contact(row) if row is not None else None

    def list_patient_contacts(self) -> list[PatientContact]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM patient_contacts ORDER BY updated_at DESC"
            ).fetchall()
        return [self._row_to_patient_contact(r) for r in rows]

    def mark_sent(self, reminder_id: str, message_sid: Optional[str]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE follow_up_reminders
                SET status = 'sent', twilio_message_sid = ?, failure_reason = NULL
                WHERE id = ?
                """,
                (message_sid, reminder_id),
            )
            conn.commit()

    def mark_delivered(self, reminder_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE follow_up_reminders
                SET status = 'delivered', failure_reason = NULL
                WHERE id = ? AND status = 'sent'
                """,
                (reminder_id,),
            )
            conn.commit()

    def mark_failed(self, reminder_id: str, reason: str) -> None:
        safe_reason = redact_secrets(reason)[:500]
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE follow_up_reminders
                SET status = 'failed', failure_reason = ?
                WHERE id = ?
                """,
                (safe_reason, reminder_id),
            )
            conn.commit()


class FollowUpReminderScheduler:
    """Manages persistent follow-up reminder records and APScheduler jobs."""

    def __init__(
        self,
        *,
        db_path: str | Path = DEFAULT_REMINDER_DB_PATH,
        twilio_client_factory: Optional[Callable[[], Any]] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.repo = ReminderRepository(db_path=db_path)
        self._twilio_client_factory = twilio_client_factory
        self._now_fn = now_fn or (lambda: datetime.now(IST))
        self.scheduler = BackgroundScheduler(timezone=IST)
        self._started = False
        self._start_lock = threading.Lock()

    def start(self) -> None:
        """Start APScheduler (idempotent) and reload pending reminders from SQLite."""
        with self._start_lock:
            if not self._started:
                self.scheduler.start()
                self._started = True
            self.reload_pending_jobs()

    def shutdown(self, wait: bool = False) -> None:
        with self._start_lock:
            if self._started:
                self.scheduler.shutdown(wait=wait)
                self._started = False

    def reload_pending_jobs(self) -> int:
        """Reload pending SQLite reminders into APScheduler on startup/restart."""
        now_ist = self._now_fn()
        pending = self.repo.list_pending()
        loaded = 0
        for rec in pending:
            run_at = datetime.fromisoformat(rec.scheduled_at).astimezone(IST)
            appt_date = date.fromisoformat(rec.appointment_date)
            if appt_date < now_ist.date():
                self.repo.mark_failed(
                    rec.id,
                    "Appointment date passed before reminder could be executed.",
                )
                continue
            if run_at <= now_ist:
                # Appointment is still today or future, but reminder time passed while offline.
                # Do not silently drop; run promptly with duplicate-send protection.
                run_at = now_ist + timedelta(seconds=1)
            self._register_job(rec.id, run_at)
            loaded += 1
        return loaded

    def _register_job(self, reminder_id: str, run_at: datetime) -> None:
        self.scheduler.add_job(
            self.execute_reminder,
            trigger=DateTrigger(run_date=run_at, timezone=IST),
            args=[reminder_id],
            id=f"followup_{reminder_id}",
            replace_existing=True,
            misfire_grace_time=300,
        )

    def _validate_reminder_inputs(
        self,
        *,
        raw_phone: str,
        consent_given: bool,
        follow_up_date: Optional[str],
        follow_up_department: Optional[str],
        source_text: Optional[str],
        language: Literal["English", "Hindi"],
    ) -> tuple[str, date, datetime, Optional[str]]:
        """Validate consent, phone, and source-verified follow-up date."""
        if not consent_given:
            raise ValueError("Explicit patient consent is required before scheduling a WhatsApp reminder.")

        phone_e164 = validate_phone_e164(raw_phone)

        # Require a source-verified follow-up date (never invent or accept unverified dates).
        verification = generate_follow_up_reminder(
            follow_up_date=follow_up_date,
            follow_up_department=follow_up_department,
            language=language,
            source_text=source_text,
        )
        if not verification.generated:
            raise ValueError(verification.reason or "Follow-up date is missing or could not be verified.")

        appt_date = parse_appointment_date(follow_up_date)
        if appt_date is None:
            raise ValueError(
                "Follow-up date must be an explicit calendar date (e.g., 20-12-2026) to schedule a reminder."
            )

        now_ist = self._now_fn()
        if appt_date < now_ist.date():
            raise ValueError("Cannot schedule a reminder for an appointment date in the past.")

        dept = follow_up_department.strip() if follow_up_department and follow_up_department.strip() else None
        return phone_e164, appt_date, now_ist, dept

    def schedule_reminder(
        self,
        *,
        raw_phone: str,
        consent_given: bool,
        follow_up_date: Optional[str],
        follow_up_department: Optional[str],
        source_text: Optional[str],
        language: Literal["English", "Hindi"] = "English",
        timing_option: str = DEFAULT_TIMING_OPTION,
        channel: ReminderChannel = "whatsapp",
    ) -> ReminderRecord:
        """Validate inputs, persist pending reminder, and schedule APScheduler job."""
        if channel not in REMINDER_CHANNELS:
            raise ValueError(f"Unsupported reminder channel '{channel}'. Choose from: {', '.join(REMINDER_CHANNELS)}")
        phone_e164, appt_date, now_ist, dept = self._validate_reminder_inputs(
            raw_phone=raw_phone,
            consent_given=consent_given,
            follow_up_date=follow_up_date,
            follow_up_department=follow_up_department,
            source_text=source_text,
            language=language,
        )

        scheduled_at = compute_scheduled_datetime(appt_date, timing_option)
        if scheduled_at <= now_ist:
            raise ValueError(
                f"Selected reminder time ({scheduled_at.strftime('%d %b %Y %I:%M %p IST')}) is in the past."
            )

        record = self.repo.create_pending(
            phone_e164=phone_e164,
            appointment_date=appt_date.isoformat(),
            scheduled_at=scheduled_at.isoformat(),
            language=language,
            department=dept,
            created_at=now_ist.isoformat(),
            channel=channel,
        )

        if self._started:
            self._register_job(record.id, scheduled_at)

        logger.info(
            "Scheduled %s follow-up reminder id=%s recipient=%s appt=%s run_at=%s",
            channel,
            record.id,
            mask_phone(record.phone_e164),
            record.appointment_date,
            record.scheduled_at,
        )
        return record

    def save_patient_details(
        self,
        *,
        patient_name: str,
        raw_phone: str,
        reminder_timings: Optional[list[str]] = None,
        reminder_channels: Optional[list[ReminderChannel]] = None,
        consent_given: bool = True,
    ) -> PatientContact:
        """Validate and persist patient name, mobile number, reminder timings, and channels."""
        cleaned_name = (patient_name or "").strip()
        if not cleaned_name:
            raise ValueError("Patient name is required.")
        if not consent_given:
            raise ValueError("Explicit patient consent is required to save details for automated reminders.")

        phone_e164 = validate_phone_e164(raw_phone)
        timings = list(reminder_timings) if reminder_timings else list(DEFAULT_PATIENT_REMINDER_TIMINGS)
        for t in timings:
            if t not in REMINDER_TIMING_OPTIONS:
                valid = ", ".join(REMINDER_TIMING_OPTIONS.keys())
                raise ValueError(f"Unsupported reminder timing '{t}'. Choose from: {valid}")

        channels = list(reminder_channels) if reminder_channels else list(DEFAULT_PATIENT_REMINDER_CHANNELS)
        for ch in channels:
            if ch not in REMINDER_CHANNELS:
                raise ValueError(f"Unsupported reminder channel '{ch}'. Choose from: {', '.join(REMINDER_CHANNELS)}")

        now_ist = self._now_fn()
        return self.repo.save_patient_contact(
            patient_name=cleaned_name,
            phone_e164=phone_e164,
            reminder_timings=timings,
            reminder_channels=channels,
            consent_given=consent_given,
            now_iso=now_ist.isoformat(),
        )

    def send_immediate_reminder(
        self,
        *,
        raw_phone: str,
        consent_given: bool,
        follow_up_date: Optional[str],
        follow_up_department: Optional[str],
        source_text: Optional[str],
        language: Literal["English", "Hindi"] = "English",
        channel: ReminderChannel = "whatsapp",
    ) -> Optional[ReminderRecord]:
        """Validate inputs, persist a reminder record, and send immediately via WhatsApp or SMS."""
        if channel not in REMINDER_CHANNELS:
            raise ValueError(f"Unsupported reminder channel '{channel}'. Choose from: {', '.join(REMINDER_CHANNELS)}")
        phone_e164, appt_date, now_ist, dept = self._validate_reminder_inputs(
            raw_phone=raw_phone,
            consent_given=consent_given,
            follow_up_date=follow_up_date,
            follow_up_department=follow_up_department,
            source_text=source_text,
            language=language,
        )
        record = self.repo.create_pending(
            phone_e164=phone_e164,
            appointment_date=appt_date.isoformat(),
            scheduled_at=now_ist.isoformat(),
            language=language,
            department=dept,
            created_at=now_ist.isoformat(),
            channel=channel,
        )
        return self.execute_reminder(record.id)

    def schedule_reminders_for_patient(
        self,
        *,
        patient: PatientContact,
        follow_up_date: Optional[str],
        follow_up_department: Optional[str],
        source_text: Optional[str],
        language: Literal["English", "Hindi"] = "English",
        send_immediately: bool = False,
    ) -> tuple[list[ReminderRecord], list[str]]:
        """Schedule configured reminder timings and channels (and optionally send immediately).

        Returns (scheduled_records, notes) where notes explains any skipped/duplicate timings.
        """
        scheduled: list[ReminderRecord] = []
        notes: list[str] = []
        channels = patient.reminder_channels or list(DEFAULT_PATIENT_REMINDER_CHANNELS)

        if send_immediately:
            for ch in channels:
                try:
                    imm_rec = self.send_immediate_reminder(
                        raw_phone=patient.phone_e164,
                        consent_given=patient.consent_given,
                        follow_up_date=follow_up_date,
                        follow_up_department=follow_up_department,
                        source_text=source_text,
                        language=language,
                        channel=ch,
                    )
                    if imm_rec is not None:
                        scheduled.append(imm_rec)
                except ValueError as exc:
                    notes.append(f"Immediate ({ch.upper()}): {exc}")

        for timing in patient.reminder_timings:
            for ch in channels:
                try:
                    rec = self.schedule_reminder(
                        raw_phone=patient.phone_e164,
                        consent_given=patient.consent_given,
                        follow_up_date=follow_up_date,
                        follow_up_department=follow_up_department,
                        source_text=source_text,
                        language=language,
                        timing_option=timing,
                        channel=ch,
                    )
                    scheduled.append(rec)
                except ValueError as exc:
                    notes.append(f"{timing} ({ch.upper()}): {exc}")

        return scheduled, notes

    def _build_twilio_client(self, channel: ReminderChannel = "whatsapp") -> tuple[Any, str, str, Optional[str]]:
        account_sid = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
        auth_token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()

        if channel == "sms":
            from_addr = os.getenv("TWILIO_SMS_FROM", "").strip()
            if not from_addr:
                raise ValueError("TWILIO_SMS_FROM is not configured.")
            template_sid = None
        else:
            wa_from = os.getenv("TWILIO_WHATSAPP_FROM", "")
            from_addr = normalize_whatsapp_from(wa_from)
            template_sid = os.getenv("TWILIO_WHATSAPP_TEMPLATE_SID", "").strip() or None

        if self._twilio_client_factory is not None:
            return self._twilio_client_factory(), from_addr, auth_token, template_sid

        if not account_sid or not auth_token:
            raise ValueError("Twilio credentials (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN) are not configured.")

        return Client(account_sid, auth_token), from_addr, auth_token, template_sid

    def execute_reminder(self, reminder_id: str) -> Optional[ReminderRecord]:
        """Execute a single pending reminder once (no automatic retry without duplicate guard)."""
        record = self.repo.claim_for_sending(reminder_id)
        if record is None:
            return self.repo.get(reminder_id)

        secrets_tuple: tuple[str, ...] = ()
        try:
            client, from_addr, auth_token, template_sid = self._build_twilio_client(channel=record.channel)
            secrets_tuple = (auth_token,)
            to_addr = record.phone_e164 if record.channel == "sms" else f"whatsapp:{record.phone_e164}"

            reminder_res = generate_follow_up_reminder(
                follow_up_date=record.appointment_date,
                follow_up_department=record.department,
                language=record.language,
                source_text=None,
            )
            if not reminder_res.generated or not reminder_res.reminder_text:
                raise ValueError(reminder_res.reason or "Could not build follow-up reminder text.")

            create_kwargs: dict[str, Any] = {
                "from_": from_addr,
                "to": to_addr,
            }
            if record.channel == "whatsapp" and template_sid:
                # Approved WhatsApp Content Template for business-initiated messages
                # outside the 24-hour customer-service window.
                appt_formatted = date.fromisoformat(record.appointment_date).strftime("%d %b %Y")
                create_kwargs["content_sid"] = template_sid
                create_kwargs["content_variables"] = json.dumps(
                    {
                        "1": appt_formatted,
                        "2": record.department or "Hospital OPD",
                    }
                )
            else:
                # Free-form text (SMS or WhatsApp Sandbox / active 24h session).
                create_kwargs["body"] = reminder_res.reminder_text

            msg = client.messages.create(**create_kwargs)
            msg_sid = getattr(msg, "sid", None)
            if not msg_sid:
                raise ValueError("Twilio did not return a message SID.")

            # Twilio acceptance (queued/accepted/sending) means 'sent', NOT 'delivered'.
            self.repo.mark_sent(record.id, msg_sid)
            logger.info(
                "Sent follow-up reminder id=%s recipient=%s status=sent",
                record.id,
                mask_phone(record.phone_e164),
            )
        except TwilioRestException as exc:
            code = getattr(exc, "code", None)
            safe_detail = redact_secrets(str(exc), extra_secrets=secrets_tuple)
            reason = format_twilio_error(code, safe_detail)
            self.repo.mark_failed(record.id, reason)
            logger.warning(
                "Failed follow-up reminder id=%s recipient=%s reason=%s",
                record.id,
                mask_phone(record.phone_e164),
                reason,
            )
        except Exception as exc:
            reason = redact_secrets(str(exc), extra_secrets=secrets_tuple)
            self.repo.mark_failed(record.id, reason)
            logger.warning(
                "Failed follow-up reminder id=%s recipient=%s reason=%s",
                record.id,
                mask_phone(record.phone_e164),
                reason,
            )

        return self.repo.get(record.id)

    def refresh_delivery_status(self, reminder_id: str) -> Optional[ReminderRecord]:
        """Poll Twilio for current message status and update delivered/failed accurately."""
        record = self.repo.get(reminder_id)
        if record is None or not record.twilio_message_sid or record.status != "sent":
            return record

        client, _, auth_token, _ = self._build_twilio_client(channel=record.channel)
        try:
            msg = client.messages(record.twilio_message_sid).fetch()
            twilio_status = (getattr(msg, "status", "") or "").lower()
            if twilio_status == "delivered":
                self.repo.mark_delivered(record.id)
            elif twilio_status in {"failed", "undelivered"}:
                err_code = getattr(msg, "error_code", None)
                err_msg = getattr(msg, "error_message", None) or f"Twilio status: {twilio_status}"
                safe_msg = redact_secrets(str(err_msg), extra_secrets=(auth_token,))
                self.repo.mark_failed(record.id, format_twilio_error(err_code, safe_msg))
        except Exception as exc:
            logger.warning(
                "Could not refresh delivery status id=%s: %s",
                record.id,
                redact_secrets(str(exc), extra_secrets=(auth_token,)),
            )
        return self.repo.get(record.id)

    def send_test_whatsapp_now(
        self,
        *,
        raw_phone: str,
        follow_up_date: Optional[str] = None,
        follow_up_department: Optional[str] = None,
        language: Literal["English", "Hindi"] = "English",
    ) -> tuple[str, str, str]:
        """Send an immediate test WhatsApp reminder without altering scheduled DB rows."""
        phone_e164 = validate_phone_e164(raw_phone)
        appt_date = parse_appointment_date(follow_up_date) if follow_up_date else None
        if appt_date is None:
            appt_date = (self._now_fn() + timedelta(days=1)).date()

        reminder_res = generate_follow_up_reminder(
            follow_up_date=appt_date.isoformat(),
            follow_up_department=follow_up_department or "Hospital OPD",
            language=language,
            source_text=None,
        )
        if not reminder_res.generated or not reminder_res.reminder_text:
            raise ValueError(reminder_res.reason or "Could not build test reminder text.")

        secrets_tuple: tuple[str, ...] = ()
        try:
            client, from_addr, auth_token, template_sid = self._build_twilio_client()
            secrets_tuple = (auth_token,)
            to_addr = f"whatsapp:{phone_e164}"

            create_kwargs: dict[str, Any] = {
                "from_": from_addr,
                "to": to_addr,
            }
            if template_sid:
                create_kwargs["content_sid"] = template_sid
                create_kwargs["content_variables"] = json.dumps(
                    {
                        "1": appt_date.strftime("%d %b %Y"),
                        "2": follow_up_department or "Hospital OPD",
                    }
                )
            else:
                create_kwargs["body"] = reminder_res.reminder_text

            msg = client.messages.create(**create_kwargs)
            msg_sid = getattr(msg, "sid", None)
            if not msg_sid:
                raise ValueError("Twilio did not return a message SID.")
            status = str(getattr(msg, "status", "queued") or "queued")
            return msg_sid, status, reminder_res.reminder_text
        except TwilioRestException as exc:
            code = getattr(exc, "code", None)
            safe_detail = redact_secrets(str(exc), extra_secrets=secrets_tuple)
            raise ValueError(format_twilio_error(code, safe_detail)) from exc
        except Exception as exc:
            raise ValueError(redact_secrets(str(exc), extra_secrets=secrets_tuple)) from exc


__all__ = [
    "DEFAULT_PATIENT_REMINDER_CHANNELS",
    "DEFAULT_PATIENT_REMINDER_TIMINGS",
    "DEFAULT_REMINDER_DB_PATH",
    "DEFAULT_TIMING_OPTION",
    "FollowUpReminderScheduler",
    "IST",
    "PatientContact",
    "REMINDER_CHANNELS",
    "REMINDER_TIMING_OPTIONS",
    "ReminderChannel",
    "ReminderRecord",
    "ReminderRepository",
    "compute_scheduled_datetime",
    "mask_phone",
]
