"""Phone number validation, E.164 normalization, and masking."""

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat


def validate_and_normalize_phone(raw_phone: str, default_region: str = "IN") -> str:
    """Validate a phone number with phonenumbers and return E.164 format.

    Raises ValueError if the input is empty, unparseable, or invalid.
    """
    if not raw_phone or not raw_phone.strip():
        raise ValueError("Phone number is required.")

    cleaned = raw_phone.strip()
    if cleaned.lower().startswith("whatsapp:"):
        cleaned = cleaned[len("whatsapp:") :].strip()

    try:
        parsed = phonenumbers.parse(cleaned, default_region)
    except NumberParseException as exc:
        raise ValueError("Invalid phone number format. Include country code (e.g., +91...).") from exc

    if not phonenumbers.is_valid_number(parsed):
        raise ValueError("Phone number is not valid.")

    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164)


def mask_phone(phone_e164: str) -> str:
    """Mask an E.164 phone number for UI and logs (e.g., '+91 ******4321')."""
    if not phone_e164:
        return ""
    cleaned = phone_e164.strip()
    if len(cleaned) <= 4:
        return "*" * len(cleaned)

    try:
        parsed = phonenumbers.parse(cleaned, None)
        cc = f"+{parsed.country_code}"
        national = str(parsed.national_number)
        if len(national) <= 4:
            return f"{cc} {'*' * len(national)}"
        return f"{cc} {'*' * (len(national) - 4)}{national[-4:]}"
    except NumberParseException:
        return f"{cleaned[:3]} {'*' * max(1, len(cleaned) - 7)}{cleaned[-4:]}"
