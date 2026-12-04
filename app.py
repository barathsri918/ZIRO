"""Streamlit UI for Discharge Summary Explainer and Diet Planner."""

import os
from dotenv import load_dotenv
import streamlit as st

load_dotenv()

from agent._llm import LLMCallError
from agent.analyze import analyze_discharge_summary
from agent.ingest import ingest_document
from agent.reminder import generate_follow_up_reminder, parse_appointment_date
from agent.reminder_scheduler import (
    DEFAULT_PATIENT_REMINDER_TIMINGS,
    DEFAULT_REMINDER_DB_PATH,
    FollowUpReminderScheduler,
    PatientContact,
    REMINDER_CHANNELS,
    REMINDER_TIMING_OPTIONS,
)
from agent.render_pdf import DISCLAIMER_TEXT, render_care_card_pdf
from agent.schedule import ScheduleItem

# ---------------------------------------------------------
# APPLICATION CONFIGURATION
# ---------------------------------------------------------

st.set_page_config(
    page_title="Discharge Summary Care Card",
    layout="centered",
)

st.title("Discharge Summary Explainer & Diet Planner")
st.caption(DISCLAIMER_TEXT)


# ---------------------------------------------------------
# BACKGROUND SERVICES
# ---------------------------------------------------------

@st.cache_resource
def _get_reminder_scheduler(_version: int = 4) -> FollowUpReminderScheduler:
    """Create and start the reminder scheduler once."""
    db_path = os.getenv(
        "REMINDER_DB_PATH",
        DEFAULT_REMINDER_DB_PATH,
    )
    scheduler = FollowUpReminderScheduler(db_path=db_path)
    scheduler.start()
    return scheduler


_reminder_scheduler = _get_reminder_scheduler()
if not hasattr(_reminder_scheduler, "send_immediate_reminder"):
    _get_reminder_scheduler.clear()
    _reminder_scheduler = _get_reminder_scheduler()


def _auto_schedule_for_saved_patient(
    patient: PatientContact,
    care_result: dict,
    *,
    send_immediately: bool = True,
) -> tuple[list, list[str]]:
    """Send immediate reminder (if requested) and schedule future WhatsApp reminders."""
    doc_obj = care_result["doc"]
    appt_date = parse_appointment_date(doc_obj.follow_up_date)
    if appt_date is None:
        return [], []
    return _reminder_scheduler.schedule_reminders_for_patient(
        patient=patient,
        follow_up_date=doc_obj.follow_up_date,
        follow_up_department=doc_obj.follow_up_department,
        source_text=care_result.get("source_text"),
        language=care_result.get("language", "English"),
        send_immediately=send_immediately,
    )


# ---------------------------------------------------------
# MEDICATION DISPLAY HELPER
# ---------------------------------------------------------

def _format_med_line(item: ScheduleItem) -> str:
    parts = [f"**{item.name}**"]

    if item.dose:
        parts.append(item.dose)

    if item.route:
        parts.append(f"({item.route})")

    meal_text = (
        item.meal_condition
        if item.meal_condition
        else "Not specified in discharge summary"
    )

    parts.append(f"— *{meal_text}*")

    if item.stated_times:
        parts.append(
            f"[at {', '.join(item.stated_times)}]"
        )

    if item.note:
        parts.append(f"({item.note})")

    if item.pharmacist_flag:
        parts.append(f"⚠️ *{item.pharmacist_flag}*")

    if item.duration:
        parts.append(f"for {item.duration}")

    return " ".join(parts)


# ---------------------------------------------------------
# TOP HORIZONTAL NAVIGATION (SUMMARY & PROFILE)
# ---------------------------------------------------------

if "saved_patient" not in st.session_state:
    st.session_state["saved_patient"] = _reminder_scheduler.repo.get_latest_patient_contact()


def _render_profile_tab() -> None:
    """Render the Patient Details and automated reminder preferences tab."""
    saved_patient: PatientContact | None = st.session_state.get("saved_patient")

    st.header("Patient Details")
    st.caption(
        "Save the patient's name and WhatsApp number. If the Discharge Summary contains a follow-up date, "
        "automated WhatsApp reminders will be scheduled to the saved number."
    )

    col_name, col_phone = st.columns(2)
    with col_name:
        patient_name_input = st.text_input(
            "Patient Name",
            value=saved_patient.patient_name if saved_patient else "",
            placeholder="e.g., Ramesh Kumar",
            key="patient_name_input",
        )

    with col_phone:
        patient_phone_input = st.text_input(
            "Mobile Number (with country code)",
            value=saved_patient.phone_e164 if saved_patient else "",
            placeholder="+91 98765 43210",
            key="patient_phone_input",
            help="Include country code (e.g. +91 98765 43210). 10-digit Indian numbers default to +91.",
        )

    default_timings = (
        [t for t in saved_patient.reminder_timings if t in REMINDER_TIMING_OPTIONS]
        if saved_patient
        else list(DEFAULT_PATIENT_REMINDER_TIMINGS)
    )
    if not default_timings:
        default_timings = list(DEFAULT_PATIENT_REMINDER_TIMINGS)

    selected_timings = st.multiselect(
        "Automated Reminder Schedule (Asia/Kolkata)",
        options=list(REMINDER_TIMING_OPTIONS.keys()),
        default=default_timings,
        key="patient_reminder_timings",
        help="Select when to send automated reminders before the follow-up date (e.g., 24 hours before, 6 hours before).",
    )

    default_channels = (
        [c for c in saved_patient.reminder_channels if c in REMINDER_CHANNELS]
        if saved_patient and getattr(saved_patient, "reminder_channels", None)
        else list(REMINDER_CHANNELS)
    )
    if not default_channels:
        default_channels = list(REMINDER_CHANNELS)

    selected_channels = st.multiselect(
        "Reminder Channels",
        options=list(REMINDER_CHANNELS),
        default=default_channels,
        format_func=lambda c: "WhatsApp" if c == "whatsapp" else "SMS",
        key="patient_reminder_channels",
        help="Choose whether to send automated follow-up reminders via WhatsApp, SMS, or both.",
    )

    patient_consent_input = st.checkbox(
        "I confirm the patient has given explicit consent to save their details and receive automated WhatsApp/SMS follow-up reminders.",
        value=saved_patient.consent_given if saved_patient else False,
        key="patient_consent_input",
    )

    if st.button("Save Patient Details", key="save_patient_details_btn"):
        if not selected_timings:
            st.warning("Please select at least one reminder timing (e.g., 24 hours before, 6 hours before).")
        elif not selected_channels:
            st.warning("Please select at least one reminder channel (WhatsApp or SMS).")
        else:
            try:
                saved_patient = _reminder_scheduler.save_patient_details(
                    patient_name=patient_name_input,
                    raw_phone=patient_phone_input,
                    reminder_timings=selected_timings,
                    reminder_channels=selected_channels,
                    consent_given=patient_consent_input,
                )
                st.session_state["saved_patient"] = saved_patient
                st.success(
                    f"Saved patient details for **{saved_patient.patient_name}** (`{saved_patient.phone_e164}`)."
                )
                existing_result = st.session_state.get("care_card_result")
                if existing_result:
                    should_send_now = not st.session_state.get("care_card_immediate_sent", False)
                    scheduled_recs, notes = _auto_schedule_for_saved_patient(
                        saved_patient,
                        existing_result,
                        send_immediately=should_send_now,
                    )
                    if should_send_now and parse_appointment_date(existing_result["doc"].follow_up_date) is not None:
                        st.session_state["care_card_immediate_sent"] = True
                    st.session_state["auto_schedule_feedback"] = {
                        "scheduled_count": len(scheduled_recs),
                        "immediate_records": (
                            [r for r in scheduled_recs if r.status != "pending"]
                            if should_send_now
                            else []
                        ),
                        "notes": notes,
                    }
            except ValueError as exc:
                st.error(str(exc))

    if saved_patient is not None:
        channels_display = ", ".join(
            "WhatsApp" if c == "whatsapp" else "SMS"
            for c in getattr(saved_patient, "reminder_channels", ["whatsapp"])
        )
        st.caption(
            f"Active Saved Patient: **{saved_patient.patient_name}** | "
            f"Mobile: `{saved_patient.phone_e164}` | "
            f"Channels: {channels_display} | "
            f"Reminders: {', '.join(saved_patient.reminder_timings)}"
        )


summary_tab, profile_tab = st.tabs(["Summary", "Profile"])

with profile_tab:
    _render_profile_tab()

with summary_tab:
    # ---------------------------------------------------------
    # SUMMARY OPTIONS (MOVED FROM SIDEBAR)
    # ---------------------------------------------------------
    col_lang, col_diet, col_allergy = st.columns([1, 1.5, 1.5])
    with col_lang:
        language = st.selectbox(
            "Output Language",
            ["English", "Hindi"],
        )
    with col_diet:
        dietary_habits = st.text_input(
            "Dietary Habits (optional)",
            placeholder="e.g., Vegetarian, diabetic-friendly home cooking",
        )
    with col_allergy:
        allergies_input = st.text_input(
            "Additional Allergies (comma-separated, optional)",
            placeholder="e.g., Penicillin, Peanuts",
        )

    # ---------------------------------------------------------
    # DOCUMENT INPUT
    # ---------------------------------------------------------

    st.subheader("1. Upload or Paste Discharge Summary")

    input_mode = st.radio(
        "Input Method",
        ["Upload PDF", "Paste Text"],
        horizontal=True,
    )

    uploaded_pdf = None
    pasted_text = ""

    if input_mode == "Upload PDF":

        uploaded_pdf = st.file_uploader(
            "Upload Discharge Summary (PDF)",
            type=["pdf"],
        )

    else:

        pasted_text = st.text_area(
            "Paste Discharge Summary Text",
            height=180,
            placeholder="Paste the discharge summary text here...",
        )


    # ---------------------------------------------------------
    # GENERATE CARE CARD
    # ---------------------------------------------------------

    if st.button("Generate Care Card", type="primary"):

        if input_mode == "Upload PDF" and uploaded_pdf is None:
            st.warning(
                "Please upload a text-based PDF file before generating a Care Card."
            )
            st.stop()

        if input_mode == "Paste Text" and not pasted_text.strip():
            st.warning(
                "Please paste your discharge summary text before generating a Care Card."
            )
            st.stop()

        pdf_bytes = (
            uploaded_pdf.getvalue()
            if uploaded_pdf is not None
            else None
        )

        ingest_res = ingest_document(
            pdf_bytes=pdf_bytes,
            pasted_text=(
                pasted_text
                if input_mode == "Paste Text"
                else None
            ),
        )

        if ingest_res.status == "scanned_or_unreadable":

            st.error(
                ingest_res.message
                or (
                    "This document could not be read safely. "
                    "Please upload a clearer text-based PDF or paste the text."
                )
            )

            st.stop()

        extra_allergies = [
            allergy.strip()
            for allergy in allergies_input.split(",")
            if allergy.strip()
        ]

        try:

            with st.spinner(
                "Analyzing discharge summary and generating care card..."
            ):

                analysis = analyze_discharge_summary(
                    ingest_res.text,
                    language=language,
                    dietary_habits=dietary_habits,
                    extra_allergies=extra_allergies,
                )

                pdf_out = render_care_card_pdf(
                    doc=analysis.doc,
                    validation=analysis.validation,
                    schedule=analysis.schedule,
                    explanation=analysis.explanation,
                    diet_red_flags=analysis.diet_red_flags,
                )

        except LLMCallError:

            st.error(
                "Could not safely analyze this discharge summary right now "
                "(AI service error or invalid response). "
                "No partial results were guessed. Please try again in a moment."
            )

            st.stop()

        except Exception:

            st.error(
                "An unexpected error occurred while processing this document. "
                "Please check your inputs and try again."
            )

            st.stop()

        # Reset confirmation checkboxes whenever a new Care Card is generated.
        st.session_state["facts_reviewed_confirm"] = False
        st.session_state["care_card_immediate_sent"] = False
        st.session_state["care_card_result"] = {
            "doc": analysis.doc,
            "validation": analysis.validation,
            "schedule": analysis.schedule,
            "explanation": analysis.explanation,
            "diet_red_flags": analysis.diet_red_flags,
            "language": language,
            "pdf_bytes": pdf_out,
            "source_text": ingest_res.text,
        }

        active_patient = st.session_state.get("saved_patient")
        if active_patient is not None:
            scheduled_recs, notes = _auto_schedule_for_saved_patient(
                active_patient,
                st.session_state["care_card_result"],
                send_immediately=True,
            )
            if parse_appointment_date(analysis.doc.follow_up_date) is not None:
                st.session_state["care_card_immediate_sent"] = True
            st.session_state["auto_schedule_feedback"] = {
                "scheduled_count": len(scheduled_recs),
                "immediate_records": [r for r in scheduled_recs if r.status != "pending"],
                "notes": notes,
            }
        else:
            st.session_state.pop("auto_schedule_feedback", None)


    # ---------------------------------------------------------
    # DISPLAY GENERATED RESULTS
    # ---------------------------------------------------------

    result = st.session_state.get("care_card_result")

    if result:

        doc = result["doc"]
        validation = result["validation"]
        schedule = result["schedule"]
        explanation = result["explanation"]
        diet_red_flags = result["diet_red_flags"]
        card_lang = result["language"]
        pdf_out = result["pdf_bytes"]

        # -----------------------------------------------------
        # ALLERGY AND VALIDATION WARNINGS
        # -----------------------------------------------------

        for warning in validation.allergy_warnings:
            st.error(warning.message)

        for conflict in validation.conflicts:
            st.warning(conflict.message)

        # -----------------------------------------------------
        # SOURCE AND EXTRACTED FACT REVIEW
        # -----------------------------------------------------

        st.subheader("2. Source & Extracted Facts Review")

        with st.expander(
            "Review Extracted Facts & Source Quotes",
            expanded=True,
        ):

            st.markdown(
                f"- **Diagnosis:** "
                f"{doc.diagnosis or 'Not specified in discharge summary'}"
            )

            st.markdown(
                f"- **Procedures:** "
                f"{', '.join(doc.procedures) if doc.procedures else 'Not specified in discharge summary'}"
            )

            st.markdown(
                f"- **Allergies:** "
                f"{', '.join(doc.allergies) if doc.allergies else 'Not specified in discharge summary'}"
            )

            st.markdown(
                f"- **Follow-Up Date:** "
                f"{doc.follow_up_date or 'No follow-up date found in document'} | "
                f"**Department:** "
                f"{doc.follow_up_department or 'Not specified in discharge summary'}"
            )

            if validation.validated_medicines:

                st.markdown("**Extracted Medicines & Source Quotes:**")

                for vm in validation.validated_medicines:

                    med = vm.medicine

                    meal_display = (
                        vm.meal_condition
                        or med.meal_timing
                        or "Not specified in discharge summary"
                    )

                    st.markdown(
                        f"- **{med.name}** | "
                        f"Dose: `{med.dose or 'Missing'}` | "
                        f"Freq: `{med.frequency_as_written or 'Missing'}` | "
                        f"Meal: `{meal_display}` | "
                        f"Duration: `{med.duration or 'Not specified'}` | "
                        f"Status: `{vm.status}`\n"
                        f"  - Source quote: `\"{med.source_quote}\"`"
                    )

            else:

                st.caption(
                    "No medications extracted from the document."
                )

            if schedule.unclear:

                st.warning(
                    f"Unclear medicines ({len(schedule.unclear)}): "
                    + ", ".join(
                        item.name for item in schedule.unclear
                    )
                    + " — confirm with your doctor or pharmacist."
                )

            if schedule.unverified:

                st.warning(
                    f"Unverified medicines excluded "
                    f"({len(schedule.unverified)}): "
                    + ", ".join(
                        item.name for item in schedule.unverified
                    )
                )

        facts_confirmed = st.checkbox(
            (
                "I have reviewed the Source & Extracted Facts Review above "
                "and confirm they match the discharge document."
            ),
            key="facts_reviewed_confirm",
        )

        # -----------------------------------------------------
        # CARE PLAN AND MEDICATION SCHEDULE
        # -----------------------------------------------------

        st.subheader("3. Care Plan & Medication Schedule")

        st.markdown("**Plain-Language Summary**")

        st.write(explanation.diagnosis_plain)

        if explanation.medicine_purposes:

            with st.expander(
                "What Each Medicine Is For",
                expanded=True,
            ):

                for mp in explanation.medicine_purposes:

                    st.markdown(
                        f"- **{mp.name}**: {mp.purpose}"
                    )

        col1, col2, col3 = st.columns(3)

        with col1:

            st.markdown("### Morning")

            if schedule.morning:

                for item in schedule.morning:
                    st.markdown(
                        f"- {_format_med_line(item)}"
                    )

            else:

                st.caption("None")

        with col2:

            st.markdown("### Afternoon")

            if schedule.afternoon:

                for item in schedule.afternoon:
                    st.markdown(
                        f"- {_format_med_line(item)}"
                    )

            else:

                st.caption("None")

        with col3:

            st.markdown("### Night")

            if schedule.night:

                for item in schedule.night:
                    st.markdown(
                        f"- {_format_med_line(item)}"
                    )

            else:

                st.caption("None")

        if schedule.flexible:

            st.markdown("#### Flexible / Other Scheduled")

            for item in schedule.flexible:
                st.markdown(
                    f"- {_format_med_line(item)}"
                )

        if schedule.as_needed:

            st.markdown("#### As Needed (SOS / PRN)")

            for item in schedule.as_needed:
                st.markdown(
                    f"- {_format_med_line(item)}"
                )

        if schedule.unclear:

            st.markdown(
                "#### Unclear — Confirm With Your Doctor or Pharmacist"
            )

            for item in schedule.unclear:

                st.warning(
                    f"{_format_med_line(item)} — {item.status}"
                )

        if schedule.unverified:

            st.markdown(
                "#### Unverified Entries (Excluded from Schedule)"
            )

            for item in schedule.unverified:

                st.warning(
                    f"**{item.name}** — "
                    "could not be verified in the source document."
                )

        # -----------------------------------------------------
        # DIET GUIDANCE
        # -----------------------------------------------------

        st.subheader(
            f"Diet Guidance ({diet_red_flags.diet_label})"
        )

        d_col1, d_col2 = st.columns(2)

        with d_col1:

            st.markdown("**Do:**")

            for item in diet_red_flags.dos:
                st.markdown(f"- {item}")

        with d_col2:

            st.markdown("**Avoid (Don't):**")

            for item in diet_red_flags.donts:
                st.markdown(f"- {item}")

        # -----------------------------------------------------
        # WARNING SIGNS
        # -----------------------------------------------------

        st.subheader(
            "Warning Signs / Red Flags (From Your Document)"
        )

        if diet_red_flags.red_flags_from_document:

            st.error(
                "\n".join(
                    f"- {item}"
                    for item in diet_red_flags.red_flags_from_document
                )
            )

        else:

            st.caption(
                "None explicitly listed in your document."
            )

        if diet_red_flags.red_flags_general:

            st.markdown(
                f"#### {diet_red_flags.red_flags_general_heading}"
            )

            for item in diet_red_flags.red_flags_general:
                st.markdown(f"- {item}")

        # -----------------------------------------------------
        # FOLLOW-UP INFORMATION
        # -----------------------------------------------------

        st.subheader("Follow-Up")

        if doc.follow_up_date or doc.follow_up_department:

            st.info(
                f"Date: "
                f"{doc.follow_up_date or 'No follow-up date was found in the document'} | "
                f"Department: "
                f"{doc.follow_up_department or 'Not specified in discharge summary'}"
            )

        else:

            st.info(
                "No follow-up date or department was found in the discharge summary."
            )

        reminder = generate_follow_up_reminder(
            follow_up_date=doc.follow_up_date,
            follow_up_department=doc.follow_up_department,
            language=card_lang,
            source_text=result.get("source_text"),
        )

        feedback_banner = st.session_state.get("auto_schedule_feedback")
        if reminder.generated and st.session_state.get("saved_patient") is None:
            st.info(
                "Save patient details and consent in the **Profile** tab to automatically send and schedule WhatsApp/SMS reminders."
            )
        if feedback_banner and reminder.generated:
            for imm_rec in feedback_banner.get("immediate_records", []):
                ch_label = "WhatsApp" if imm_rec.channel == "whatsapp" else "SMS"
                if imm_rec.status in {"sent", "delivered"}:
                    st.success(
                        f"Immediate {ch_label} follow-up reminder sent to `{imm_rec.phone_e164}` "
                        f"(SID: `{imm_rec.twilio_message_sid}`)."
                    )
                elif imm_rec.status == "failed":
                    st.error(
                        f"Immediate {ch_label} reminder failed: {imm_rec.failure_reason}"
                    )
            for note in feedback_banner.get("notes", []):
                if "already scheduled" not in note.lower():
                    st.warning(f"Automated reminder note: {note}")

        st.caption(DISCLAIMER_TEXT)

        # -----------------------------------------------------
        # DOWNLOAD SECTION
        # -----------------------------------------------------

        st.subheader("4. Download Care Card")

        if not facts_confirmed:

            st.info(
                "Please review the **Source & Extracted Facts Review** above "
                "and check the confirmation box to download the Care Card PDF "
                "or view/copy the follow-up reminder."
            )

        else:

            # -------------------------------------------------
            # COPYABLE REMINDER
            # -------------------------------------------------

            st.markdown(
                "**Copyable WhatsApp / SMS Follow-Up Reminder**"
            )

            if reminder.generated and reminder.reminder_text:

                st.code(
                    reminder.reminder_text,
                    language=None,
                )

            elif reminder.reason:

                st.caption(
                    f"Follow-up reminder not generated: {reminder.reason}"
                )

            # -------------------------------------------------
            # PDF DOWNLOAD
            # -------------------------------------------------

            st.download_button(
                label="Download Care Card PDF",
                data=pdf_out,
                file_name="discharge_care_card.pdf",
                mime="application/pdf",
            )

            # -------------------------------------------------
            # AUTOMATED WHATSAPP REMINDERS FOR SAVED PATIENT
            # -------------------------------------------------

            verified_appt_date = (
                parse_appointment_date(doc.follow_up_date)
                if reminder.generated
                else None
            )
            current_patient: PatientContact | None = st.session_state.get("saved_patient")

            if verified_appt_date is not None and reminder.reminder_text:
                st.divider()
                st.subheader("Automated Follow-up Reminders (WhatsApp & SMS)")

                if current_patient is None:
                    st.info(
                        "Save the patient's name and mobile number in the **Profile** tab "
                        "to automatically schedule WhatsApp & SMS reminders for this follow-up date."
                    )
                else:
                    st.caption(
                        f"Reminders for **{current_patient.patient_name}** (`{current_patient.phone_e164}`) "
                        f"— Appointment: **{verified_appt_date.strftime('%d %b %Y')}**"
                    )

                    feedback = st.session_state.get("auto_schedule_feedback")
                    if feedback:
                        for note in feedback.get("notes", []):
                            if "already scheduled" not in note.lower():
                                st.caption(f"Note ({note})")

                    appt_records = _reminder_scheduler.repo.list_for_appointment(
                        current_patient.phone_e164,
                        verified_appt_date.isoformat(),
                    )
                    if appt_records:
                        for rec in appt_records:
                            ch_label = "WhatsApp" if getattr(rec, "channel", "whatsapp") == "whatsapp" else "SMS"
                            st.markdown(
                                f"- **[{ch_label}]** **Scheduled:** `{rec.scheduled_at}` | "
                                f"**Status:** `{rec.status}`"
                                + (
                                    f" | **Twilio SID:** `{rec.twilio_message_sid}`"
                                    if rec.twilio_message_sid
                                    else ""
                                )
                            )
                            if rec.failure_reason:
                                st.error(f"Delivery error: {rec.failure_reason}")
                            if rec.status == "sent" and st.button(
                                "Refresh Delivery Status",
                                key=f"refresh_sched_status_{rec.id}",
                            ):
                                with st.spinner("Refreshing delivery status..."):
                                    _reminder_scheduler.refresh_delivery_status(rec.id)
                                st.rerun()
                    else:
                        st.caption("No reminders scheduled yet for this follow-up date.")