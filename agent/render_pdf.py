"""Stage 6: ReportLab Care Card PDF generator (in-memory, Devanagari-capable).

Why this module registers NotoSansDevanagari at startup:
- Standard ReportLab Helvetica does not contain Devanagari glyphs, which would
  render Hindi text as blank boxes.
- Bundling assets/fonts/NotoSansDevanagari-Regular.ttf ensures Hindi and
  mixed English/Hindi care cards render reliably on any host (local, HF Spaces,
  Streamlit Cloud) without relying on OS-installed fonts.
- Everything is generated in an in-memory BytesIO buffer; nothing is saved to disk.
"""

import io
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from agent.diet import DietAndRedFlags
from agent.explain import PlainLanguageExplanation
from agent.schedule import MedicationSchedule, ScheduleItem
from agent.schemas import Document
from agent.validate import ValidationResult

DISCLAIMER_TEXT = "Informational only. Does not replace your doctor's or pharmacist's advice."

_FONT_NAME = "NotoSansDevanagari"
_FONT_PATH = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "NotoSansDevanagari-Regular.ttf"


def _ensure_font_registered() -> str:
    """Register NotoSansDevanagari once at startup if available."""
    if _FONT_NAME in pdfmetrics.getRegisteredFontNames():
        return _FONT_NAME
    if _FONT_PATH.exists():
        pdfmetrics.registerFont(TTFont(_FONT_NAME, str(_FONT_PATH)))
        return _FONT_NAME
    return "Helvetica"


# Register at import time so startup fails fast if font registration has issues.
ACTIVE_FONT = _ensure_font_registered()


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    """Escape XML special characters so arbitrary clinical strings never break ReportLab."""
    return Paragraph(escape(text), style)


def _format_item_line(item: ScheduleItem) -> str:
    parts = [item.name]
    if item.dose:
        parts.append(item.dose)
    if item.route:
        parts.append(f"({item.route})")
    if item.meal_condition:
        parts.append(f"- {item.meal_condition}")
    if item.stated_times:
        parts.append(f"[at {', '.join(item.stated_times)}]")
    if item.note:
        parts.append(f"({item.note})")
    if item.pharmacist_flag:
        parts.append(f"[{item.pharmacist_flag}]")
    if item.duration:
        parts.append(f"for {item.duration}")
    return " ".join(parts)


def render_care_card_pdf(
    *,
    doc: Document,
    validation: ValidationResult,
    schedule: MedicationSchedule,
    explanation: Optional[PlainLanguageExplanation],
    diet_red_flags: Optional[DietAndRedFlags],
) -> bytes:
    """Render the complete patient care card to in-memory PDF bytes."""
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
    title_style = ParagraphStyle(
        "CardTitle", parent=base["Title"], fontName=font_name, fontSize=16, leading=20, spaceAfter=4
    )
    disclaimer_style = ParagraphStyle(
        "Disclaimer",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#4B5563"),
        spaceAfter=8,
    )
    h2_style = ParagraphStyle(
        "SectionH2",
        parent=base["Heading2"],
        fontName=font_name,
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#1E3A8A"),
        spaceBefore=8,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "CardBody", parent=base["Normal"], fontName=font_name, fontSize=10, leading=14, spaceAfter=3
    )
    warn_red_style = ParagraphStyle(
        "WarnRed",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#991B1B"),
    )
    warn_yellow_style = ParagraphStyle(
        "WarnYellow",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#92400E"),
    )

    story: list = []
    story.append(_p("Discharge Care Card", title_style))
    story.append(_p(DISCLAIMER_TEXT, disclaimer_style))

    # 1. Allergy warnings banner first.
    if validation.allergy_warnings:
        banner_rows = [[_p(w.message, warn_red_style)] for w in validation.allergy_warnings]
        tbl = Table(banner_rows, colWidths=[180 * mm])
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FEE2E2")),
                    ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#DC2626")),
                    ("PADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(tbl)
        story.append(Spacer(1, 6))

    # Conflict warnings if any.
    if validation.conflicts:
        c_rows = [[_p(c.message, warn_yellow_style)] for c in validation.conflicts]
        ctbl = Table(c_rows, colWidths=[180 * mm])
        ctbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FEF3C7")),
                    ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#D97706")),
                    ("PADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(ctbl)
        story.append(Spacer(1, 6))

    # 2. Plain-language diagnosis & medicine purposes.
    if explanation:
        story.append(_p("What Happened (Plain Language)", h2_style))
        story.append(_p(explanation.diagnosis_plain, body_style))
        if explanation.medicine_purposes:
            story.append(_p("Medicine Purposes", h2_style))
            for mp in explanation.medicine_purposes:
                story.append(_p(f"• {mp.name}: {mp.purpose}", body_style))
    elif doc.diagnosis:
        story.append(_p("Diagnosis", h2_style))
        story.append(_p(doc.diagnosis, body_style))

    # 3. Morning / Afternoon / Night schedule.
    story.append(_p("Daily Medication Schedule", h2_style))
    for slot_label, items in [
        ("Morning", schedule.morning),
        ("Afternoon", schedule.afternoon),
        ("Night", schedule.night),
    ]:
        story.append(_p(f"{slot_label}:", body_style))
        if items:
            for item in items:
                story.append(_p(f"  • {_format_item_line(item)}", body_style))
        else:
            story.append(_p("  • None", body_style))

    if schedule.flexible:
        story.append(_p("Flexible / Other Scheduled:", body_style))
        for item in schedule.flexible:
            story.append(_p(f"  • {_format_item_line(item)}", body_style))

    if schedule.as_needed:
        story.append(_p("As Needed (SOS / PRN):", body_style))
        for item in schedule.as_needed:
            story.append(_p(f"  • {_format_item_line(item)}", body_style))

    # 4. Unclear (yellow) / Unverified.
    if schedule.unclear:
        story.append(_p("Unclear - Confirm with your doctor or pharmacist", h2_style))
        u_rows = [[_p(f"• {_format_item_line(item)} ({item.status})", warn_yellow_style)] for item in schedule.unclear]
        utbl = Table(u_rows, colWidths=[180 * mm])
        utbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FEF9C3")),
                    ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#CA8A04")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(utbl)

    if schedule.unverified:
        story.append(_p("Unverified Entries (Excluded from Schedule)", h2_style))
        for item in schedule.unverified:
            story.append(_p(f"• {item.name} — not verified in source text", warn_yellow_style))

    # 5. Diet dos/don'ts.
    if diet_red_flags:
        story.append(_p(f"Diet ({diet_red_flags.diet_label})", h2_style))
        story.append(_p("Do:", body_style))
        for d in diet_red_flags.dos:
            story.append(_p(f"  • {d}", body_style))
        story.append(_p("Avoid (Don't):", body_style))
        for d in diet_red_flags.donts:
            story.append(_p(f"  • {d}", body_style))

        # 6. Red flags (strictly separated).
        story.append(_p("Warning Signs / Red Flags (From Your Document)", h2_style))
        if diet_red_flags.red_flags_from_document:
            for rf in diet_red_flags.red_flags_from_document:
                story.append(_p(f"  • {rf}", warn_red_style))
        else:
            story.append(_p("  • None explicitly listed in your document.", body_style))

        if diet_red_flags.red_flags_general:
            story.append(_p(diet_red_flags.red_flags_general_heading, h2_style))
            for rf in diet_red_flags.red_flags_general:
                story.append(_p(f"  • {rf}", body_style))

    # 7. Follow-up.
    if doc.follow_up_date or doc.follow_up_department:
        story.append(_p("Follow-Up", h2_style))
        fu_parts = []
        if doc.follow_up_date:
            fu_parts.append(f"Date: {doc.follow_up_date}")
        if doc.follow_up_department:
            fu_parts.append(f"Department: {doc.follow_up_department}")
        story.append(_p(" | ".join(fu_parts), body_style))

    story.append(Spacer(1, 10))
    story.append(_p(DISCLAIMER_TEXT, disclaimer_style))

    pdf_doc.build(story)
    return buffer.getvalue()
