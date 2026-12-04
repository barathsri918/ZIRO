
"""Stage 6: ReportLab Care Card PDF generator (minimalist monochrome, Devanagari-capable).

Why this module registers NotoSansDevanagari at startup:
- Standard ReportLab Helvetica does not contain Devanagari glyphs, which would
  render Hindi text as blank boxes.
- Bundling assets/fonts/NotoSansDevanagari-Regular.ttf ensures Hindi and
  mixed English/Hindi care cards render reliably on any host (local, HF Spaces,
  Streamlit Cloud) without relying on OS-installed fonts.
- Everything is generated in an in-memory BytesIO buffer; nothing is saved to disk.
"""

import io
import re
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from agent.diet import DietAndRedFlags
from agent.explain import PlainLanguageExplanation
from agent.schedule import MedicationSchedule, ScheduleItem
from agent.schemas import Document
from agent.validate import ValidationResult

DISCLAIMER_TEXT = "Informational only. Does not replace your doctor's or pharmacist's advice."
UNCLEAR_CONSULT_REMINDER = (
    "If any medication dose, timing, or instruction is unclear or missing, "
    "please confirm with your doctor or pharmacist before taking it."
)
NOT_SPECIFIED_TEXT = "Not specified in discharge summary"

_FONT_NAME = "NotoSansDevanagari"
_FONT_PATH = (
    Path(__file__).resolve().parent.parent
    / "assets"
    / "fonts"
    / "NotoSansDevanagari-Regular.ttf"
)

# Strictly monochrome palette.
_BLACK = colors.HexColor("#000000")
_DARK_GREY = colors.HexColor("#262626")
_MUTED_GREY = colors.HexColor("#525252")
_RULE_GREY = colors.HexColor("#BFBFBF")
_BOX_BORDER = colors.HexColor("#404040")
_WHITE = colors.white


def _ensure_font_registered() -> str:
    """Register NotoSansDevanagari once if the bundled font is available."""
    if _FONT_NAME in pdfmetrics.getRegisteredFontNames():
        return _FONT_NAME

    if _FONT_PATH.exists():
        pdfmetrics.registerFont(TTFont(_FONT_NAME, str(_FONT_PATH)))
        return _FONT_NAME

    return "Helvetica"


# Register at import time so startup fails fast if font registration has issues.
ACTIVE_FONT = _ensure_font_registered()


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    """Escape XML special characters so clinical strings cannot break ReportLab."""
    return Paragraph(escape(str(text)), style)


def _divider(
    space_before: float = 4,
    space_after: float = 6,
) -> HRFlowable:
    return HRFlowable(
        width="100%",
        thickness=0.6,
        color=_RULE_GREY,
        spaceBefore=space_before,
        spaceAfter=space_after,
    )


def _dedupe_warnings(
    items: list[str],
    exclude: Optional[list[str]] = None,
) -> list[str]:
    """Remove exact/near-duplicate warning strings without changing their wording."""
    seen: set[str] = set()

    if exclude:
        for ex in exclude:
            norm = re.sub(r"\s+", " ", ex).strip().casefold().rstrip(".")
            if norm:
                seen.add(norm)

    result: list[str] = []

    for item in items:
        cleaned = item.strip()
        if not cleaned:
            continue

        norm = re.sub(r"\s+", " ", cleaned).strip().casefold().rstrip(".")

        if norm in seen:
            continue

        seen.add(norm)
        result.append(cleaned)

    return result


def _format_frequency_text(item: ScheduleItem) -> str:
    """Format frequency without inventing missing timing instructions."""
    parts: list[str] = []

    if item.frequency_as_written and item.frequency_as_written.strip():
        frequency = item.frequency_as_written.strip()
    else:
        frequency = NOT_SPECIFIED_TEXT

    parts.append(frequency)

    if item.stated_times:
        parts.append(f"at {', '.join(item.stated_times)}")

    if item.note:
        parts.append(f"({item.note})")

    return " ".join(parts)


def _format_item_line(item: ScheduleItem) -> str:
    """Format one medication while explicitly preserving missing instructions.

    This helper is retained as a compatibility interface for existing callers
    and tests. It never infers a dose, timing, route, meal instruction, or duration.
    """
    dose = item.dose or NOT_SPECIFIED_TEXT
    route = item.route or NOT_SPECIFIED_TEXT
    frequency = _format_frequency_text(item)
    meal = item.meal_condition or NOT_SPECIFIED_TEXT
    duration = item.duration or NOT_SPECIFIED_TEXT

    parts = [
        item.name,
        f"Dose: {dose}",
        f"Route: {route}",
        f"Frequency: {frequency}",
        f"Meal: {meal}",
        f"Duration: {duration}",
    ]

    if item.pharmacist_flag:
        parts.append(
            f"Confirm with doctor/pharmacist: {item.pharmacist_flag}"
        )

    if item.status:
        parts.append(f"Status: {item.status}")

    return " | ".join(parts)


def _format_unclear_item(item: ScheduleItem) -> str:
    """Format an unclear medicine and show every missing instruction explicitly."""
    dose = item.dose or NOT_SPECIFIED_TEXT
    route = item.route or NOT_SPECIFIED_TEXT
    frequency = _format_frequency_text(item)
    meal = item.meal_condition or NOT_SPECIFIED_TEXT
    duration = item.duration or NOT_SPECIFIED_TEXT

    flag = (
        f" | Note: {item.pharmacist_flag}"
        if item.pharmacist_flag
        else ""
    )

    return (
        f"{item.name} — Dose: {dose} | Route: {route} | "
        f"Freq: {frequency} | Meal: {meal} | "
        f"Duration: {duration}{flag} [{item.status}]"
    )


def render_care_card_pdf(
    *,
    doc: Document,
    validation: ValidationResult,
    schedule: MedicationSchedule,
    explanation: Optional[PlainLanguageExplanation],
    diet_red_flags: Optional[DietAndRedFlags],
) -> bytes:
    """Render the complete patient care card to in-memory monochrome PDF bytes."""
    font_name = _ensure_font_registered()
    buffer = io.BytesIO()

    pdf_doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title="Discharge Care Card",
    )

    base = getSampleStyleSheet()

    header_title_style = ParagraphStyle(
        "CardHeaderTitle",
        parent=base["Title"],
        fontName=font_name,
        fontSize=15,
        leading=19,
        textColor=_BLACK,
        alignment=0,
        spaceAfter=1,
    )

    header_sub_style = ParagraphStyle(
        "CardHeaderSub",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=11,
        textColor=_MUTED_GREY,
        spaceAfter=3,
    )

    disclaimer_style = ParagraphStyle(
        "Disclaimer",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=11.5,
        textColor=_MUTED_GREY,
        spaceAfter=4,
    )

    section_style = ParagraphStyle(
        "SectionHeading",
        parent=base["Heading2"],
        fontName=font_name,
        fontSize=10.5,
        leading=14,
        textColor=_BLACK,
        spaceBefore=8,
        spaceAfter=3,
        keepWithNext=True,
    )

    sub_style = ParagraphStyle(
        "SubHeading",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=9.5,
        leading=13,
        textColor=_BLACK,
        spaceBefore=4,
        spaceAfter=2,
        keepWithNext=True,
    )

    body_style = ParagraphStyle(
        "CardBody",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=9.5,
        leading=13,
        textColor=_DARK_GREY,
        spaceAfter=2,
    )

    table_header_style = ParagraphStyle(
        "TableHeader",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=11,
        textColor=_BLACK,
    )

    table_cell_style = ParagraphStyle(
        "TableCell",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=11.5,
        textColor=_DARK_GREY,
    )

    alert_style = ParagraphStyle(
        "MonoAlert",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=9,
        leading=12.5,
        textColor=_BLACK,
    )

    followup_style = ParagraphStyle(
        "FollowUpHighlight",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=10.5,
        leading=14.5,
        textColor=_BLACK,
    )

    story: list = []

    # ---------------------------------------------------------
    # HEADER
    # ---------------------------------------------------------
    story.append(_p("DISCHARGE CARE CARD", header_title_style))
    story.append(
        _p("PATIENT INFORMATION & HOME CARE GUIDE", header_sub_style)
    )
    story.append(_p(DISCLAIMER_TEXT, disclaimer_style))
    story.append(_divider(space_before=2, space_after=6))

    # ---------------------------------------------------------
    # ALLERGY WARNINGS
    # ---------------------------------------------------------
    if validation.allergy_warnings:
        rows = [
            [_p(f"ALLERGY ALERT: {warning.message}", alert_style)]
            for warning in validation.allergy_warnings
        ]

        table = Table(rows, colWidths=[180 * mm])

        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), _WHITE),
                    ("BOX", (0, 0), (-1, -1), 1.0, _BLACK),
                    ("LINEBELOW", (0, 0), (-1, -2), 0.4, _RULE_GREY),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )

        story.append(table)
        story.append(Spacer(1, 5))

    # ---------------------------------------------------------
    # MEDICATION CONFLICTS
    # ---------------------------------------------------------
    if validation.conflicts:
        rows = [
            [_p(f"MEDICATION CONFLICT: {conflict.message}", alert_style)]
            for conflict in validation.conflicts
        ]

        conflict_table = Table(rows, colWidths=[180 * mm])

        conflict_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), _WHITE),
                    ("BOX", (0, 0), (-1, -1), 0.8, _BOX_BORDER),
                    ("LINEBELOW", (0, 0), (-1, -2), 0.4, _RULE_GREY),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )

        story.append(conflict_table)
        story.append(Spacer(1, 5))

    # ---------------------------------------------------------
    # 01 — WHAT HAPPENED
    # ---------------------------------------------------------
    story.append(_p("01 — WHAT HAPPENED", section_style))
    story.append(_divider(space_before=0, space_after=4))

    if explanation and explanation.diagnosis_plain:
        story.append(_p(explanation.diagnosis_plain, body_style))

        if doc.procedures:
            story.append(
                _p(f"Procedures: {', '.join(doc.procedures)}", body_style)
            )

        if explanation.medicine_purposes:
            story.append(_p("Medicine Purposes:", sub_style))

            for medicine_purpose in explanation.medicine_purposes:
                story.append(
                    _p(
                        f"• {medicine_purpose.name}: "
                        f"{medicine_purpose.purpose}",
                        body_style,
                    )
                )

    elif doc.diagnosis or doc.procedures:
        if doc.diagnosis:
            story.append(_p(f"Diagnosis: {doc.diagnosis}", body_style))

        if doc.procedures:
            story.append(
                _p(f"Procedures: {', '.join(doc.procedures)}", body_style)
            )

    else:
        story.append(_p(NOT_SPECIFIED_TEXT, body_style))

    # ---------------------------------------------------------
    # 02 — MEDICATION SCHEDULE
    # ---------------------------------------------------------
    story.append(_p("02 — MEDICATION SCHEDULE", section_style))
    story.append(_divider(space_before=0, space_after=4))

    confirmed_slots = [
        ("Morning", schedule.morning),
        ("Afternoon", schedule.afternoon),
        ("Night", schedule.night),
        ("Flexible", schedule.flexible),
        ("As Needed (SOS)", schedule.as_needed),
    ]

    medication_rows: list[list[Paragraph]] = [
        [
            _p("Timing", table_header_style),
            _p("Medicine", table_header_style),
            _p("Dose & Route", table_header_style),
            _p("Frequency & Meal", table_header_style),
            _p("Duration", table_header_style),
        ]
    ]

    for slot_label, items in confirmed_slots:
        for item in items:
            medicine_label = item.name

            if item.pharmacist_flag:
                medicine_label = (
                    f"{item.name}\n"
                    f"[Confirm with doctor/pharmacist: "
                    f"{item.pharmacist_flag}]"
                )

            dose_text = item.dose or NOT_SPECIFIED_TEXT
            route_text = item.route or NOT_SPECIFIED_TEXT
            frequency_text = _format_frequency_text(item)
            meal_text = item.meal_condition or NOT_SPECIFIED_TEXT
            duration_text = item.duration or NOT_SPECIFIED_TEXT

            medication_rows.append(
                [
                    _p(slot_label, table_cell_style),
                    _p(medicine_label, table_cell_style),
                    _p(
                        f"Dose: {dose_text}\nRoute: {route_text}",
                        table_cell_style,
                    ),
                    _p(
                        f"Freq: {frequency_text}\nMeal: {meal_text}",
                        table_cell_style,
                    ),
                    _p(duration_text, table_cell_style),
                ]
            )

    if len(medication_rows) > 1:
        medication_table = Table(
            medication_rows,
            colWidths=[
                24 * mm,
                38 * mm,
                34 * mm,
                54 * mm,
                30 * mm,
            ],
            repeatRows=1,
            splitByRow=1,
        )

        medication_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), _WHITE),
                    ("LINEABOVE", (0, 0), (-1, 0), 0.8, _BLACK),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.8, _BLACK),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.4, _RULE_GREY),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )

        story.append(medication_table)

    else:
        story.append(
            _p("No confirmed scheduled medications.", body_style)
        )

    # Unclear medication entries.
    if schedule.unclear:
        story.append(
            _p(
                "Unclear Medications — Confirm With Your Doctor or Pharmacist:",
                sub_style,
            )
        )

        unclear_rows = [
            [_p(f"• {_format_unclear_item(item)}", alert_style)]
            for item in schedule.unclear
        ]

        unclear_table = Table(
            unclear_rows,
            colWidths=[180 * mm],
            splitByRow=1,
        )

        unclear_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), _WHITE),
                    ("BOX", (0, 0), (-1, -1), 0.8, _BOX_BORDER),
                    ("LINEBELOW", (0, 0), (-1, -2), 0.4, _RULE_GREY),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )

        story.append(unclear_table)

    # Unverified medication entries.
    if schedule.unverified:
        story.append(
            _p(
                "Unverified Entries (Excluded from Confirmed Schedule):",
                sub_style,
            )
        )

        for item in schedule.unverified:
            story.append(
                _p(
                    f"• {item.name} — excluded (could not be verified in "
                    "discharge summary; confirm with doctor/pharmacist)",
                    body_style,
                )
            )

    # ---------------------------------------------------------
    # 03 — DIET GUIDANCE
    # ---------------------------------------------------------
    story.append(_p("03 — DIET GUIDANCE", section_style))
    story.append(_divider(space_before=0, space_after=4))

    if diet_red_flags:
        story.append(
            _p(f"Source: {diet_red_flags.diet_label}", disclaimer_style)
        )

        dos_lines = (
            "\n".join(f"• {item}" for item in diet_red_flags.dos)
            if diet_red_flags.dos
            else f"• {NOT_SPECIFIED_TEXT}"
        )

        donts_lines = (
            "\n".join(f"• {item}" for item in diet_red_flags.donts)
            if diet_red_flags.donts
            else f"• {NOT_SPECIFIED_TEXT}"
        )

        diet_table = Table(
            [
                [
                    _p("Recommended Foods & Habits", table_header_style),
                    _p("Foods & Habits to Avoid", table_header_style),
                ],
                [
                    _p(dos_lines, table_cell_style),
                    _p(donts_lines, table_cell_style),
                ],
            ],
            colWidths=[90 * mm, 90 * mm],
            splitByRow=1,
        )

        diet_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), _WHITE),
                    ("LINEABOVE", (0, 0), (-1, 0), 0.8, _BLACK),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.6, _BOX_BORDER),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.4, _RULE_GREY),
                    ("LINEBEFORE", (1, 0), (1, -1), 0.4, _RULE_GREY),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )

        story.append(diet_table)

    else:
        story.append(_p(NOT_SPECIFIED_TEXT, body_style))

    # ---------------------------------------------------------
    # 04 — WARNING SIGNS
    # ---------------------------------------------------------
    story.append(_p("04 — WARNING SIGNS", section_style))
    story.append(_divider(space_before=0, space_after=4))

    document_warnings = _dedupe_warnings(
        diet_red_flags.red_flags_from_document
        if diet_red_flags
        else (doc.warning_signs_in_document or [])
    )

    story.append(
        _p("From Your Discharge Summary:", sub_style)
    )

    if document_warnings:
        for warning in document_warnings:
            story.append(_p(f"• {warning}", body_style))

    else:
        story.append(
            _p("• None explicitly listed in your document.", body_style)
        )

    if diet_red_flags and diet_red_flags.red_flags_general:
        general_warnings = _dedupe_warnings(
            diet_red_flags.red_flags_general,
            exclude=document_warnings,
        )

        if general_warnings:
            story.append(
                _p(
                    f"{diet_red_flags.red_flags_general_heading}:",
                    sub_style,
                )
            )

            for warning in general_warnings:
                story.append(_p(f"• {warning}", body_style))

    # ---------------------------------------------------------
    # 05 — FOLLOW-UP
    # ---------------------------------------------------------
    if doc.follow_up_date and doc.follow_up_date.strip():
        follow_up_date = doc.follow_up_date.strip()
    else:
        follow_up_date = NOT_SPECIFIED_TEXT

    if doc.follow_up_department and doc.follow_up_department.strip():
        follow_up_department = doc.follow_up_department.strip()
    else:
        follow_up_department = NOT_SPECIFIED_TEXT

    follow_up_box = Table(
        [
            [
                _p(
                    f"Follow-Up Date: {follow_up_date}\n"
                    f"Department / Clinic: {follow_up_department}",
                    followup_style,
                )
            ]
        ],
        colWidths=[180 * mm],
    )

    follow_up_box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _WHITE),
                ("BOX", (0, 0), (-1, -1), 1.0, _BLACK),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )

    story.append(
        KeepTogether(
            [
                _p("05 — FOLLOW-UP", section_style),
                _divider(space_before=0, space_after=4),
                follow_up_box,
            ]
        )
    )

    # ---------------------------------------------------------
    # FOOTER
    # ---------------------------------------------------------
    story.append(Spacer(1, 8))
    story.append(_divider(space_before=2, space_after=4))

    story.append(
        KeepTogether(
            [
                _p(DISCLAIMER_TEXT, disclaimer_style),
                _p(UNCLEAR_CONSULT_REMINDER, disclaimer_style),
            ]
        )
    )

    pdf_doc.build(story)

    return buffer.getvalue()
