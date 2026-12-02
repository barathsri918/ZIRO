"""Stage 7: Template-based WhatsApp/SMS follow-up reminder generator.

Why this module uses templates instead of an LLM:
- A follow-up reminder only needs the validated follow-up date and department.
- Deterministic templates guarantee the date is never altered or hallucinated.
- If no follow-up date is present, it refuses to invent one and explains why.
"""

import re
from typing import Literal, Optional
from dateutil import parser as date_parser
from pydantic import BaseModel


class ReminderResult(BaseModel):
    """Outcome of generating a WhatsApp/SMS follow-up reminder."""

    generated: bool
    reminder_text: Optional[str] = None
    reason: Optional[str] = None


def _format_date_clearly(raw_date: str) -> str:
    """Format an explicit calendar date as 'DD Mon YYYY'; keep relative text verbatim."""
    cleaned = raw_date.strip()
    # Only attempt calendar parsing if the string looks like a date with digits.
    if not re.search(r"\d{4}|\d{1,2}[-/]\d{1,2}", cleaned):
        return cleaned
    try:
        # Prefer day-first for common discharge formats like 15-12-2026 unless ISO YYYY-MM-DD.
        dayfirst = not bool(re.match(r"^\d{4}[-/]", cleaned))
        dt = date_parser.parse(cleaned, dayfirst=dayfirst, fuzzy=False)
        return dt.strftime("%d %b %Y")
    except (ValueError, OverflowError):
        return cleaned


def generate_follow_up_reminder(
    *,
    follow_up_date: Optional[str],
    follow_up_department: Optional[str],
    language: Literal["English", "Hindi"] = "English",
) -> ReminderResult:
    """Generate a short WhatsApp/SMS reminder, or return nothing with a clear reason."""
    if not follow_up_date or not follow_up_date.strip():
        return ReminderResult(
            generated=False,
            reminder_text=None,
            reason="No follow-up date was stated in the discharge summary.",
        )

    formatted_date = _format_date_clearly(follow_up_date)
    dept = follow_up_department.strip() if follow_up_department and follow_up_department.strip() else None

    if language == "Hindi":
        dept_part = f" ({dept})" if dept else ""
        text = (
            f"रिमाइंडर: आपका फॉलो-अप अपॉइंटमेंट {formatted_date}{dept_part} को है। "
            "कृपया अपनी डिस्चार्ज समरी और चल रही दवाइयां साथ लेकर आएं।"
        )
    else:
        dept_part = f" at {dept}" if dept else ""
        text = (
            f"Reminder: Your hospital follow-up visit is on {formatted_date}{dept_part}. "
            "Please bring your discharge summary and current medicines."
        )

    return ReminderResult(
        generated=True,
        reminder_text=text,
        reason=None,
    )
