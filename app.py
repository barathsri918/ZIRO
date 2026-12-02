"""Stage 5 & Stage 6: Streamlit UI with Care Card, Notification Settings, and Dashboard."""

import streamlit as st

from agent._llm import LLMCallError
from agent.diet import generate_diet_and_red_flags
from agent.explain import explain_document
from agent.extract import extract_document
from agent.ingest import ingest_document
from agent.notifications.config import CONSENT_TEXT_V1, CONSENT_TEXT_VERSION, NotificationConfig, load_config
from agent.notifications.dashboard import (
    cancel_pending_notification,
    get_masked_dashboard_rows,
    retry_failed_notification,
    run_retention_purge,
    send_test_message,
    verify_dashboard_password,
)
from agent.notifications.phone import validate_and_normalize_phone
from agent.notifications.repository import NotificationRepository
from agent.notifications.scheduler import schedule_appointment_reminders
from agent.reminder import generate_follow_up_reminder
from agent.render_pdf import DISCLAIMER_TEXT, render_care_card_pdf
from agent.schedule import ScheduleItem, build_schedule
from agent.validate import validate_document

st.set_page_config(page_title="Discharge Summary Care Card", layout="centered")
st.title("Discharge Summary Explainer & Diet Planner")
st.caption(DISCLAIMER_TEXT)


def _format_med_line(item: ScheduleItem) -> str:
    parts = [f"**{item.name}**"]
    if item.dose:
        parts.append(item.dose)
    if item.route:
        parts.append(f"({item.route})")
    if item.meal_condition:
        parts.append(f"— *{item.meal_condition}*")
    if item.stated_times:
        parts.append(f"[at {', '.join(item.stated_times)}]")
    if item.note:
        parts.append(f"({item.note})")
    if item.pharmacist_flag:
        parts.append(f"⚠️ *{item.pharmacist_flag}*")
    if item.duration:
        parts.append(f"for {item.duration}")
    return " ".join(parts)


def _get_repo() -> tuple[NotificationConfig, NotificationRepository | None, str | None]:
    cfg = load_config()
    try:
        return cfg, NotificationRepository(cfg.database_url, cfg.data_encryption_key), None
    except ValueError as exc:
        return cfg, None, str(exc)


with st.sidebar:
    language = st.selectbox("Output Language", ["English", "Hindi"])
    dietary_habits = st.text_input(
        "Dietary Habits (optional)",
        placeholder="e.g., Vegetarian, diabetic-friendly home cooking",
    )
    allergies_input = st.text_input(
        "Additional Allergies (comma-separated, optional)",
        placeholder="e.g., Penicillin, Peanuts",
    )

tab_care, tab_dashboard = st.tabs(["Care Card & Reminder Opt-In", "Patient Notifications"])

with tab_care:
    input_mode = st.radio("Input Method", ["Upload PDF", "Paste Text"], horizontal=True)
    uploaded_pdf = None
    pasted_text = ""

    if input_mode == "Upload PDF":
        uploaded_pdf = st.file_uploader("Upload Discharge Summary (PDF)", type=["pdf"])
    else:
        pasted_text = st.text_area(
            "Paste Discharge Summary Text",
            height=180,
            placeholder="Paste the discharge summary text here...",
        )

    if st.button("Generate Care Card", type="primary"):
        pdf_bytes = uploaded_pdf.getvalue() if uploaded_pdf is not None else None
        ingest_res = ingest_document(
            pdf_bytes=pdf_bytes,
            pasted_text=pasted_text if input_mode == "Paste Text" else None,
        )

        if ingest_res.status == "scanned_or_unreadable":
            st.error(ingest_res.message or "Document is unreadable. Please provide a clearer document.")
            st.stop()

        extra_allergies = [a.strip() for a in allergies_input.split(",") if a.strip()]

        try:
            with st.spinner("Extracting clinical details..."):
                doc = extract_document(ingest_res.text)

            validation = validate_document(doc, ingest_res.text, extra_allergies=extra_allergies)
            schedule = build_schedule(validation)

            with st.spinner("Generating plain-language explanation and diet guidance..."):
                explanation = explain_document(doc, validation, language=language)
                diet_red_flags = generate_diet_and_red_flags(
                    doc,
                    dietary_habits=dietary_habits,
                    extra_allergies=extra_allergies,
                    language=language,
                )
        except LLMCallError as exc:
            st.error(f"Could not complete analysis safely: {exc}")
            st.stop()

        st.session_state["care_card_result"] = {
            "doc": doc,
            "validation": validation,
            "schedule": schedule,
            "explanation": explanation,
            "diet_red_flags": diet_red_flags,
            "language": language,
        }

    result = st.session_state.get("care_card_result")
    if result:
        doc = result["doc"]
        validation = result["validation"]
        schedule = result["schedule"]
        explanation = result["explanation"]
        diet_red_flags = result["diet_red_flags"]
        card_lang = result["language"]

        for warning in validation.allergy_warnings:
            st.error(warning.message)

        for conflict in validation.conflicts:
            st.warning(conflict.message)

        st.subheader("Plain-Language Summary")
        st.write(explanation.diagnosis_plain)
        if explanation.medicine_purposes:
            with st.expander("What Each Medicine Is For", expanded=True):
                for mp in explanation.medicine_purposes:
                    st.markdown(f"- **{mp.name}**: {mp.purpose}")

        st.subheader("Daily Medication Schedule")
        col1, col2, col3 = st.columns(3)
        with col1:
            st.markdown("### Morning")
            if schedule.morning:
                for item in schedule.morning:
                    st.markdown(f"- {_format_med_line(item)}")
            else:
                st.caption("None")
        with col2:
            st.markdown("### Afternoon")
            if schedule.afternoon:
                for item in schedule.afternoon:
                    st.markdown(f"- {_format_med_line(item)}")
            else:
                st.caption("None")
        with col3:
            st.markdown("### Night")
            if schedule.night:
                for item in schedule.night:
                    st.markdown(f"- {_format_med_line(item)}")
            else:
                st.caption("None")

        if schedule.flexible:
            st.markdown("#### Flexible / Other Scheduled")
            for item in schedule.flexible:
                st.markdown(f"- {_format_med_line(item)}")

        if schedule.as_needed:
            st.markdown("#### As Needed (SOS / PRN)")
            for item in schedule.as_needed:
                st.markdown(f"- {_format_med_line(item)}")

        if schedule.unclear:
            st.subheader("Unclear — Confirm With Your Doctor or Pharmacist")
            for item in schedule.unclear:
                st.warning(f"{_format_med_line(item)} — {item.status}")

        if schedule.unverified:
            st.subheader("Unverified Entries (Excluded from Schedule)")
            for item in schedule.unverified:
                st.warning(f"**{item.name}** — could not be verified in the source document.")

        st.subheader(f"Diet Guidance ({diet_red_flags.diet_label})")
        d_col1, d_col2 = st.columns(2)
        with d_col1:
            st.markdown("**Do:**")
            for d in diet_red_flags.dos:
                st.markdown(f"- {d}")
        with d_col2:
            st.markdown("**Avoid (Don't):**")
            for d in diet_red_flags.donts:
                st.markdown(f"- {d}")

        st.subheader("Warning Signs / Red Flags (From Your Document)")
        if diet_red_flags.red_flags_from_document:
            st.error("\n".join(f"- {rf}" for rf in diet_red_flags.red_flags_from_document))
        else:
            st.caption("None explicitly listed in your document.")

        if diet_red_flags.red_flags_general:
            st.markdown(f"#### {diet_red_flags.red_flags_general_heading}")
            for rf in diet_red_flags.red_flags_general:
                st.markdown(f"- {rf}")

        if doc.follow_up_date or doc.follow_up_department:
            st.subheader("Follow-Up")
            st.info(
                f"Date: {doc.follow_up_date or 'Not specified'} | "
                f"Department: {doc.follow_up_department or 'Not specified'}"
            )

        reminder = generate_follow_up_reminder(
            follow_up_date=doc.follow_up_date,
            follow_up_department=doc.follow_up_department,
            language=card_lang,
        )
        if reminder.generated and reminder.reminder_text:
            st.text_area("WhatsApp / SMS Follow-Up Reminder", value=reminder.reminder_text, height=80)
        elif reminder.reason:
            st.caption(f"Follow-up reminder not generated: {reminder.reason}")

        st.caption(DISCLAIMER_TEXT)
        pdf_out = render_care_card_pdf(
            doc=doc,
            validation=validation,
            schedule=schedule,
            explanation=explanation,
            diet_red_flags=diet_red_flags,
        )
        st.download_button(
            label="Download Care Card PDF",
            data=pdf_out,
            file_name="discharge_care_card.pdf",
            mime="application/pdf",
        )

    st.divider()
    st.subheader("Patient Notification Settings")
    cfg, repo, repo_err = _get_repo()
    if repo_err:
        st.info(f"Notification storage not configured: {repo_err}")
    elif repo is not None:
        with st.form("notification_settings_form"):
            p_name = st.text_input("Patient Name (optional)")
            p_phone = st.text_input("Mobile Number with Country Code", placeholder="+91 98765 43210")
            p_lang = st.selectbox("Reminder Language", ["English", "Hindi"])
            p_chan = st.selectbox("Preferred Channel", ["WhatsApp", "SMS", "Both"])
            st.info(f"Consent ({CONSENT_TEXT_VERSION}): {CONSENT_TEXT_V1}")
            p_consent = st.checkbox("I agree to the reminder consent above.")
            col_save, col_delete = st.columns(2)
            save_clicked = col_save.form_submit_button("Save & Schedule Reminders")
            delete_clicked = col_delete.form_submit_button("Delete my data")

        if save_clicked:
            if not p_consent:
                st.error("Consent is required before saving or scheduling reminders.")
            else:
                try:
                    e164 = validate_and_normalize_phone(p_phone)
                    cid = repo.create_contact(
                        patient_name=p_name,
                        phone_e164=e164,
                        preferred_language=p_lang,
                        preferred_channel=p_chan,
                        consent_given=True,
                        consent_text_version=CONSENT_TEXT_VERSION,
                    )
                    follow_date = result["doc"].follow_up_date if result else None
                    follow_dept = result["doc"].follow_up_department if result else None
                    outcome = schedule_appointment_reminders(
                        repo,
                        cfg,
                        contact_id=cid,
                        raw_appointment_date=follow_date,
                        department=follow_dept,
                    )
                    if outcome.scheduled:
                        st.success(
                            f"Saved consent and scheduled {len(outcome.created_log_ids)} reminder(s) "
                            f"(skipped past offsets: {', '.join(outcome.skipped_offsets) or 'none'})."
                        )
                    else:
                        st.warning(f"Contact saved, but reminders not scheduled: {outcome.reason}")
                except ValueError as exc:
                    st.error(str(exc))

        if delete_clicked:
            try:
                e164 = validate_and_normalize_phone(p_phone)
                removed = repo.delete_patient_by_phone(e164)
                st.success(f"Deleted {removed} patient record(s) and all linked appointments/logs.")
            except ValueError as exc:
                st.error(str(exc))

with tab_dashboard:
    st.subheader("Patient Notifications")
    cfg, repo, repo_err = _get_repo()
    if repo_err or repo is None:
        st.info(f"Notification storage not configured: {repo_err}")
    elif not cfg.dashboard_password:
        st.warning("Dashboard is locked. Set DASHBOARD_PASSWORD in your environment to enable access.")
    else:
        entered_pw = st.text_input("Dashboard Password", type="password", key="dash_pw")
        authed, auth_msg = verify_dashboard_password(cfg.dashboard_password, entered_pw)
        if not authed:
            st.info(auth_msg)
        else:
            st.caption(f"Mode: `{cfg.notify_mode}` | Retention: {cfg.retention_days} days")
            if st.button("Run Retention Purge"):
                purged = run_retention_purge(repo, cfg.retention_days)
                st.success(f"Purged {purged} expired appointment(s).")

            rows = get_masked_dashboard_rows(repo)
            if not rows:
                st.info("No notification logs found.")
            else:
                for row in rows:
                    with st.container(border=True):
                        st.markdown(
                            f"**{row['patient_name']}** ({row['phone_masked']}) | "
                            f"Appt: {row['appointment_date']} ({row['department']}) | "
                            f"{row['channel']} {row['offset_label']}"
                        )
                        st.caption(
                            f"Consent: {row['consent_status']} | Status: **{row['delivery_status']}** | "
                            f"Attempts: {row['attempt_count']}"
                        )
                        if row["last_error"]:
                            st.error(f"Error: {row['last_error']}")

                        b1, b2 = st.columns(2)
                        if row["can_retry"] and b1.button("Retry", key=f"retry_{row['log_id']}"):
                            retry_failed_notification(repo, int(row["log_id"]))
                            st.rerun()
                        if row["can_cancel"] and b2.button("Cancel", key=f"cancel_{row['log_id']}"):
                            cancel_pending_notification(repo, int(row["log_id"]))
                            st.rerun()

            st.divider()
            st.markdown("#### Send Test Message")
            with st.form("test_message_form"):
                t_phone = st.text_input("Allowlisted Test Number", placeholder="+919876543210")
                t_chan = st.selectbox("Channel", ["WhatsApp", "SMS"], key="test_chan")
                t_lang = st.selectbox("Language", ["English", "Hindi"], key="test_lang")
                t_confirm = st.checkbox("I confirm sending a test message to this allowlisted number.")
                t_submit = st.form_submit_button("Send Test Message")

            if t_submit:
                try:
                    t_res = send_test_message(
                        cfg,
                        raw_phone=t_phone,
                        channel=t_chan,
                        language=t_lang,
                        confirmed=t_confirm,
                    )
                    if t_res.accepted:
                        st.success(f"Test message accepted ({t_res.provider}, status={t_res.delivery_status}).")
                    else:
                        st.error(t_res.error or "Test message failed.")
                except ValueError as exc:
                    st.error(str(exc))
