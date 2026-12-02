"""Parameterized repository layer with Fernet phone encryption and atomic claims."""

from datetime import datetime, timezone
from typing import Any, Optional
from cryptography.fernet import Fernet, InvalidToken

from agent.notifications.config import redact_secrets
from agent.notifications.database import get_connection, init_db, is_postgres_url


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class NotificationRepository:
    """Database-backed repository; no scheduler state is ever held in memory."""

    def __init__(self, database_url: str, encryption_key: str) -> None:
        self.database_url = database_url
        self._is_pg = is_postgres_url(database_url)
        if not encryption_key or not encryption_key.strip():
            raise ValueError("DATA_ENCRYPTION_KEY is required to encrypt patient phone numbers.")
        self._fernet = Fernet(encryption_key.strip().encode("utf-8"))
        init_db(database_url)

    def _ph(self) -> str:
        return "%s" if self._is_pg else "?"

    def _encrypt_phone(self, phone_e164: str) -> str:
        return self._fernet.encrypt(phone_e164.encode("utf-8")).decode("utf-8")

    def decrypt_phone(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("Unable to decrypt stored phone number with DATA_ENCRYPTION_KEY.") from exc

    def _connect(self) -> Any:
        return get_connection(self.database_url)

    def _rows_to_dicts(self, cur: Any, rows: list[Any]) -> list[dict[str, Any]]:
        if self._is_pg:
            cols = [desc[0] for desc in cur.description]
            return [dict(zip(cols, r)) for r in rows]
        return [dict(r) for r in rows]

    def create_contact(
        self,
        *,
        patient_name: Optional[str],
        phone_e164: str,
        preferred_language: str,
        preferred_channel: str,
        consent_given: bool,
        consent_text_version: str,
    ) -> int:
        now = _utc_now_iso()
        encrypted = self._encrypt_phone(phone_e164)
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            sql = (
                f"INSERT INTO patient_contacts "
                f"(patient_name, phone_e164, preferred_language, preferred_channel, "
                f"consent_given, consent_timestamp, consent_text_version) "
                f"VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p})"
            )
            if self._is_pg:
                sql += " RETURNING id"
            cur.execute(
                sql,
                (
                    patient_name.strip() if patient_name and patient_name.strip() else None,
                    encrypted,
                    preferred_language,
                    preferred_channel,
                    1 if consent_given else 0,
                    now if consent_given else None,
                    consent_text_version if consent_given else None,
                ),
            )
            contact_id = cur.fetchone()[0] if self._is_pg else cur.lastrowid
            if self._is_pg:
                conn.commit()
            return int(contact_id)
        finally:
            conn.close()

    def get_contact(self, contact_id: int) -> Optional[dict[str, Any]]:
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT * FROM patient_contacts WHERE id = {p} AND deleted_at IS NULL",
                (contact_id,),
            )
            rows = cur.fetchall()
            if not rows:
                return None
            record = self._rows_to_dicts(cur, rows)[0]
            record["phone_e164"] = self.decrypt_phone(record["phone_e164"])
            return record
        finally:
            conn.close()

    def list_contacts(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT * FROM patient_contacts WHERE deleted_at IS NULL ORDER BY id DESC")
            rows = self._rows_to_dicts(cur, cur.fetchall())
            for r in rows:
                r["phone_e164"] = self.decrypt_phone(r["phone_e164"])
            return rows
        finally:
            conn.close()

    def record_opt_out_by_id(self, contact_id: int) -> int:
        """Mark contact opted out and immediately cancel all pending reminders."""
        now = _utc_now_iso()
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            if not self._is_pg:
                cur.execute("BEGIN IMMEDIATE")
            cur.execute(
                f"UPDATE patient_contacts SET opted_out_at = {p}, consent_given = 0 WHERE id = {p}",
                (now, contact_id),
            )
            cur.execute(
                f"UPDATE notification_logs SET delivery_status = 'cancelled' "
                f"WHERE delivery_status = 'pending' AND appointment_id IN ("
                f"SELECT id FROM appointments WHERE patient_contact_id = {p})",
                (contact_id,),
            )
            cancelled = cur.rowcount
            conn.commit()
            return int(cancelled)
        finally:
            conn.close()

    def record_opt_out_by_phone(self, phone_e164: str) -> int:
        """Find matching non-deleted contacts for a phone number and opt them out."""
        cancelled_total = 0
        for contact in self.list_contacts():
            if contact["phone_e164"] == phone_e164:
                cancelled_total += self.record_opt_out_by_id(contact["id"])
        return cancelled_total

    def delete_patient_data(self, contact_id: int) -> bool:
        """Hard-delete contact, appointments, and notification logs (cascade)."""
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(f"DELETE FROM patient_contacts WHERE id = {p}", (contact_id,))
            deleted = cur.rowcount > 0
            if self._is_pg:
                conn.commit()
            return deleted
        finally:
            conn.close()

    def delete_patient_by_phone(self, phone_e164: str) -> int:
        """Hard-delete all records matching a validated E.164 phone number."""
        deleted_count = 0
        for contact in self.list_contacts():
            if contact["phone_e164"] == phone_e164:
                if self.delete_patient_data(contact["id"]):
                    deleted_count += 1
        return deleted_count

    def create_appointment(
        self,
        *,
        patient_contact_id: int,
        appointment_date: str,
        department: Optional[str],
    ) -> int:
        now = _utc_now_iso()
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            sql = (
                f"INSERT INTO appointments (patient_contact_id, appointment_date, department, created_at, status) "
                f"VALUES ({p}, {p}, {p}, {p}, 'active')"
            )
            if self._is_pg:
                sql += " RETURNING id"
            cur.execute(sql, (patient_contact_id, appointment_date, department, now))
            appt_id = cur.fetchone()[0] if self._is_pg else cur.lastrowid
            if self._is_pg:
                conn.commit()
            return int(appt_id)
        finally:
            conn.close()

    def cancel_appointment(self, appointment_id: int) -> int:
        """Cancel an appointment and all its pending reminders."""
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            if not self._is_pg:
                cur.execute("BEGIN IMMEDIATE")
            cur.execute(
                f"UPDATE appointments SET status = 'cancelled' WHERE id = {p}",
                (appointment_id,),
            )
            cur.execute(
                f"UPDATE notification_logs SET delivery_status = 'cancelled' "
                f"WHERE appointment_id = {p} AND delivery_status = 'pending'",
                (appointment_id,),
            )
            cancelled = cur.rowcount
            conn.commit()
            return int(cancelled)
        finally:
            conn.close()

    def insert_notification_log(
        self,
        *,
        appointment_id: int,
        channel: str,
        offset_label: str,
        scheduled_time: str,
        delivery_status: str = "pending",
        last_error: Optional[str] = None,
    ) -> Optional[int]:
        """Insert a notification row; returns None if UNIQUE constraint already exists."""
        now = _utc_now_iso()
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            if self._is_pg:
                cur.execute(
                    f"INSERT INTO notification_logs "
                    f"(appointment_id, channel, offset_label, scheduled_time, delivery_status, last_error, created_at) "
                    f"VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}) "
                    f"ON CONFLICT (appointment_id, channel, offset_label) DO NOTHING RETURNING id",
                    (appointment_id, channel, offset_label, scheduled_time, delivery_status, last_error, now),
                )
                row = cur.fetchone()
                conn.commit()
                return int(row[0]) if row else None
            else:
                cur.execute(
                    f"INSERT OR IGNORE INTO notification_logs "
                    f"(appointment_id, channel, offset_label, scheduled_time, delivery_status, last_error, created_at) "
                    f"VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p})",
                    (appointment_id, channel, offset_label, scheduled_time, delivery_status, last_error, now),
                )
                if cur.rowcount == 0:
                    return None
                return int(cur.lastrowid)
        finally:
            conn.close()

    def claim_due_notifications(self, now_iso: Optional[str] = None, limit: int = 20) -> list[dict[str, Any]]:
        """Atomically claim due pending notifications so two workers cannot double-send."""
        now_val = now_iso or _utc_now_iso()
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            if self._is_pg:
                cur.execute(
                    f"WITH due AS ("
                    f"  SELECT id FROM notification_logs "
                    f"  WHERE delivery_status = 'pending' AND scheduled_time <= {p} "
                    f"  ORDER BY scheduled_time ASC LIMIT {p} FOR UPDATE SKIP LOCKED"
                    f") "
                    f"UPDATE notification_logs SET delivery_status = 'sending', sent_time = {p} "
                    f"FROM due WHERE notification_logs.id = due.id RETURNING notification_logs.*",
                    (now_val, limit, _utc_now_iso()),
                )
                claimed = self._rows_to_dicts(cur, cur.fetchall())
                conn.commit()
                return claimed

            cur.execute("BEGIN IMMEDIATE")
            cur.execute(
                f"SELECT id FROM notification_logs "
                f"WHERE delivery_status = 'pending' AND scheduled_time <= {p} "
                f"ORDER BY scheduled_time ASC LIMIT {p}",
                (now_val, limit),
            )
            ids = [r[0] for r in cur.fetchall()]
            if not ids:
                conn.commit()
                return []

            placeholders = ", ".join(p for _ in ids)
            claim_ts = _utc_now_iso()
            cur.execute(
                f"UPDATE notification_logs SET delivery_status = 'sending', sent_time = {p} "
                f"WHERE id IN ({placeholders}) AND delivery_status = 'pending'",
                [claim_ts, *ids],
            )
            cur.execute(
                f"SELECT * FROM notification_logs WHERE id IN ({placeholders})",
                ids,
            )
            claimed = self._rows_to_dicts(cur, cur.fetchall())
            conn.commit()
            return claimed
        finally:
            conn.close()

    def recover_stuck_sending(self, cutoff_iso: str) -> int:
        """Reset rows stuck in 'sending' past the timeout back to 'pending'."""
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"UPDATE notification_logs SET delivery_status = 'pending', sent_time = NULL "
                f"WHERE delivery_status = 'sending' AND sent_time IS NOT NULL AND sent_time <= {p}",
                (cutoff_iso,),
            )
            count = cur.rowcount
            if self._is_pg:
                conn.commit()
            return int(count)
        finally:
            conn.close()

    def mark_sent(self, log_id: int, provider: str, provider_message_id: Optional[str]) -> None:
        """Record provider acceptance ('sent' only — never 'delivered')."""
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"UPDATE notification_logs SET delivery_status = 'sent', sent_time = {p}, "
                f"provider = {p}, provider_message_id = {p}, attempt_count = attempt_count + 1, "
                f"last_error = NULL WHERE id = {p}",
                (_utc_now_iso(), provider, provider_message_id, log_id),
            )
            if self._is_pg:
                conn.commit()
        finally:
            conn.close()

    def mark_attempt_result(
        self,
        log_id: int,
        *,
        delivery_status: str,
        provider: Optional[str] = None,
        error: Optional[str] = None,
        increment_attempt: bool = True,
    ) -> None:
        """Update a notification log after a failed, skipped, or retry-pending attempt."""
        p = self._ph()
        safe_err = redact_secrets(error) if error else None
        inc = "attempt_count + 1" if increment_attempt else "attempt_count"
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"UPDATE notification_logs SET delivery_status = {p}, provider = COALESCE({p}, provider), "
                f"last_error = {p}, attempt_count = {inc} WHERE id = {p}",
                (delivery_status, provider, safe_err, log_id),
            )
            if self._is_pg:
                conn.commit()
        finally:
            conn.close()

    def update_delivery_status_by_provider_id(
        self,
        provider_message_id: str,
        delivery_status: str,
        error: Optional[str] = None,
    ) -> int:
        """Update delivery status from a verified Twilio webhook callback."""
        p = self._ph()
        safe_err = redact_secrets(error) if error else None
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"UPDATE notification_logs SET delivery_status = {p}, last_error = COALESCE({p}, last_error) "
                f"WHERE provider_message_id = {p}",
                (delivery_status, safe_err, provider_message_id),
            )
            updated = cur.rowcount
            if self._is_pg:
                conn.commit()
            return int(updated)
        finally:
            conn.close()

    def list_dashboard_rows(self) -> list[dict[str, Any]]:
        """Return joined notification, appointment, and decrypted contact rows for dashboard."""
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT nl.*, a.appointment_date, a.department, a.status AS appointment_status, "
                "pc.id AS contact_id, pc.patient_name, pc.phone_e164, pc.preferred_language, "
                "pc.consent_given, pc.opted_out_at "
                "FROM notification_logs nl "
                "JOIN appointments a ON nl.appointment_id = a.id "
                "JOIN patient_contacts pc ON a.patient_contact_id = pc.id "
                "WHERE pc.deleted_at IS NULL "
                "ORDER BY nl.scheduled_time DESC, nl.id DESC"
            )
            rows = self._rows_to_dicts(cur, cur.fetchall())
            for r in rows:
                r["phone_e164"] = self.decrypt_phone(r["phone_e164"])
            return rows
        finally:
            conn.close()

    def get_log_with_context(self, log_id: int) -> Optional[dict[str, Any]]:
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT nl.*, a.appointment_date, a.department, a.status AS appointment_status, "
                f"pc.id AS contact_id, pc.patient_name, pc.phone_e164, pc.preferred_language, "
                f"pc.consent_given, pc.opted_out_at "
                f"FROM notification_logs nl "
                f"JOIN appointments a ON nl.appointment_id = a.id "
                f"JOIN patient_contacts pc ON a.patient_contact_id = pc.id "
                f"WHERE nl.id = {p} AND pc.deleted_at IS NULL",
                (log_id,),
            )
            rows = cur.fetchall()
            if not rows:
                return None
            row = self._rows_to_dicts(cur, rows)[0]
            row["phone_e164"] = self.decrypt_phone(row["phone_e164"])
            return row
        finally:
            conn.close()

    def purge_expired_data(self, cutoff_date_iso: str) -> int:
        """Delete appointments (and cascaded logs) older than retention cutoff."""
        p = self._ph()
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(f"DELETE FROM appointments WHERE appointment_date < {p}", (cutoff_date_iso,))
            removed = cur.rowcount
            if self._is_pg:
                conn.commit()
            return int(removed)
        finally:
            conn.close()
