"""Stage 3: Deterministic safety validation and frequency parsing.

Why this module is pure Python (no LLM):
- Dosing schedules, source verification, allergy checks, and conflict detection
  are safety-critical. Deterministic code guarantees reproducible, auditable
  behavior and prevents LLM hallucinations from reaching the patient's schedule.
"""

import re
from typing import Literal, Optional
from pydantic import BaseModel, Field
from agent.schemas import Document, Medicine

UNCLEAR_STATUS = "UNCLEAR - confirm with your doctor or pharmacist"
UNVERIFIED_STATUS = "unverified"
VERIFIED_STATUS = "verified"

# Drug-class map for possible cross-reactivity warnings (case-insensitive).
DRUG_CLASS_MAP: dict[str, list[str]] = {
    "penicillin": [
        "amoxicillin",
        "ampicillin",
        "piperacillin",
        "amoxiclav",
        "augmentin",
        "cloxacillin",
        "flucloxacillin",
        "penicillin",
    ],
    "cephalosporin": [
        "cefixime",
        "ceftriaxone",
        "cefuroxime",
        "cephalexin",
        "cefpodoxime",
        "cefazolin",
    ],
    "sulfa": [
        "sulfamethoxazole",
        "cotrimoxazole",
        "bactrim",
        "sulfasalazine",
    ],
    "sulfonamide": [
        "sulfamethoxazole",
        "cotrimoxazole",
        "bactrim",
        "sulfasalazine",
    ],
    "nsaid": [
        "ibuprofen",
        "diclofenac",
        "naproxen",
        "aceclofenac",
        "ketorolac",
        "aspirin",
        "indomethacin",
    ],
    "macrolide": [
        "azithromycin",
        "erythromycin",
        "clarithromycin",
    ],
    "fluoroquinolone": [
        "ciprofloxacin",
        "levofloxacin",
        "ofloxacin",
        "moxifloxacin",
    ],
    "statin": [
        "atorvastatin",
        "rosuvastatin",
        "simvastatin",
    ],
}

_FORM_PREFIX_RE = re.compile(
    r"^(?:tab\.?|tablet|cap\.?|capsule|inj\.?|injection|syp\.?|syrup|drops?|oint\.?|ointment|cream|gel|inhaler)\s+",
    re.IGNORECASE,
)
_PATTERN_3SLOT_RE = re.compile(r"\b([0-9]+|½)\s*[-/]\s*([0-9]+|½)\s*[-/]\s*([0-9]+|½)\b")
_TIME_RE = re.compile(r"\b(?:[01]?\d|2[0-3])(?::[0-5]\d)?\s*(?:am|pm)\b|\b(?:[01]?\d|2[0-3]):[0-5]\d\b", re.IGNORECASE)


class ParsedFrequency(BaseModel):
    """Deterministic parse of a medicine's written frequency."""

    category: Literal["scheduled", "flexible", "as_needed", "unclear"]
    slots: list[Literal["morning", "afternoon", "night"]] = Field(default_factory=list)
    note: Optional[str] = None
    stated_times: list[str] = Field(default_factory=list)
    pharmacist_flag: Optional[str] = None


class ValidatedMedicine(BaseModel):
    """A medicine enriched with deterministic verification and schedule metadata."""

    medicine: Medicine
    normalized_name: str
    status: Literal[
        "verified",
        "unverified",
        "UNCLEAR - confirm with your doctor or pharmacist",
    ]
    exclude_from_schedule: bool
    parsed_frequency: ParsedFrequency
    meal_condition: Optional[Literal["before food", "after food", "with food"]] = None


class AllergyWarning(BaseModel):
    """Allergy-to-medication match."""

    allergy: str
    medicine_name: str
    match_type: Literal["direct", "possible"]
    message: str


class ConflictWarning(BaseModel):
    """Duplicate or contradictory medication entry requiring clinician review."""

    medicine_name: str
    reasons: list[str]
    message: str


class ValidationResult(BaseModel):
    """Complete deterministic safety and verification report for a Document."""

    validated_medicines: list[ValidatedMedicine] = Field(default_factory=list)
    allergy_warnings: list[AllergyWarning] = Field(default_factory=list)
    conflicts: list[ConflictWarning] = Field(default_factory=list)


def _normalize_text(text: str) -> str:
    """Collapse whitespace and casefold for resilient substring matching."""
    return re.sub(r"\s+", " ", text).strip().casefold()


def _normalize_drug_name(name: str) -> str:
    """Strip common dosage-form prefixes so 'Tab Paracetamol' and 'Paracetamol' group together."""
    cleaned = _normalize_text(name)
    cleaned = _FORM_PREFIX_RE.sub("", cleaned).strip()
    return cleaned


def verify_source_quote(source_quote: str, source_text: str) -> bool:
    """Confirm the extracted source_quote actually exists in the source document."""
    norm_quote = _normalize_text(source_quote)
    if not norm_quote:
        return False
    return norm_quote in _normalize_text(source_text)


def parse_meal_timing(
    meal_timing: Optional[str],
    frequency_as_written: Optional[str] = None,
) -> Optional[Literal["before food", "after food", "with food"]]:
    """Deterministically normalize AC/PC and plain-text meal instructions."""
    combined = " ".join(part for part in (meal_timing, frequency_as_written) if part).casefold()
    if not combined:
        return None

    has_before = bool(re.search(r"\b(ac|a\.c\.|before\s+food|before\s+meals?|empty\s+stomach)\b", combined))
    has_after = bool(re.search(r"\b(pc|p\.c\.|after\s+food|after\s+meals?)\b", combined))
    has_with = bool(re.search(r"\b(with\s+food|with\s+meals?)\b", combined))

    # If contradictory meal timings appear in the same entry, return None so it isn't guessed.
    if sum([has_before, has_after, has_with]) > 1:
        return None
    if has_before:
        return "before food"
    if has_after:
        return "after food"
    if has_with:
        return "with food"
    return None


def parse_frequency(frequency_as_written: Optional[str]) -> ParsedFrequency:
    """Deterministically map clinical abbreviations and 1-0-1 patterns to slots.

    Never invents clock times; only preserves times explicitly stated in text.
    """
    if not frequency_as_written or not frequency_as_written.strip():
        return ParsedFrequency(category="unclear")

    raw = frequency_as_written.strip()
    lowered = raw.casefold()
    stated_times = [m.group(0).strip() for m in _TIME_RE.finditer(raw)]

    # 1. SOS / PRN -> never scheduled.
    if re.search(r"\b(sos|s\.o\.s\.|prn|p\.r\.n\.|when\s+needed|as\s+needed|if\s+needed)\b", lowered):
        return ParsedFrequency(
            category="as_needed",
            slots=[],
            note="only when needed",
            stated_times=stated_times,
        )

    # 2. Explicit 1-0-1 / 1-1-1 / 0-0-1 style slots.
    match_3 = _PATTERN_3SLOT_RE.search(lowered)
    if match_3:
        m_val, a_val, n_val = match_3.groups()
        slots: list[Literal["morning", "afternoon", "night"]] = []
        if m_val != "0":
            slots.append("morning")
        if a_val != "0":
            slots.append("afternoon")
        if n_val != "0":
            slots.append("night")
        if not slots:
            return ParsedFrequency(category="unclear", stated_times=stated_times)
        return ParsedFrequency(
            category="scheduled",
            slots=slots,
            stated_times=stated_times,
        )

    # 3. HS (bedtime/night).
    if re.search(r"\b(hs|h\.s\.|bedtime|at\s+night|at\s+bedtime)\b", lowered):
        return ParsedFrequency(
            category="scheduled",
            slots=["night"],
            note="bedtime/night",
            stated_times=stated_times,
        )

    # 4. QID (4x daily) -> flag if no stated times.
    if re.search(r"\b(qid|q\.i\.d\.|four\s+times\s+(?:a\s+day|daily)|4x\s*(?:daily|a\s+day)?)\b", lowered):
        if stated_times:
            return ParsedFrequency(
                category="flexible",
                slots=[],
                note="4 times daily at stated times",
                stated_times=stated_times,
            )
        return ParsedFrequency(
            category="flexible",
            slots=[],
            note="4 times daily",
            stated_times=[],
            pharmacist_flag="confirm timings with pharmacist",
        )

    # 5. TDS / TID (3x daily) -> morning + afternoon + night.
    if re.search(r"\b(tds|t\.d\.s\.|tid|t\.i\.d\.|thrice\s+daily|three\s+times\s+(?:a\s+day|daily)|3x\s*(?:daily|a\s+day)?)\b", lowered):
        return ParsedFrequency(
            category="scheduled",
            slots=["morning", "afternoon", "night"],
            stated_times=stated_times,
        )

    # 6. BD / BID (2x daily) -> morning + night.
    if re.search(r"\b(bd|b\.d\.|bid|b\.i\.d\.|twice\s+(?:a\s+day|daily)|2x\s*(?:daily|a\s+day)?)\b", lowered):
        return ParsedFrequency(
            category="scheduled",
            slots=["morning", "night"],
            stated_times=stated_times,
        )

    # 7. OD / QD (once daily).
    if re.search(r"\b(od|o\.d\.|qd|q\.d\.|once\s+(?:a\s+day|daily)|1x\s*(?:daily|a\s+day)?)\b", lowered):
        explicit_slots: list[Literal["morning", "afternoon", "night"]] = []
        for slot_name in ("morning", "afternoon", "night"):
            if re.search(rf"\b{slot_name}\b", lowered):
                explicit_slots.append(slot_name)  # type: ignore[arg-type]
        if explicit_slots:
            return ParsedFrequency(
                category="scheduled",
                slots=explicit_slots,
                stated_times=stated_times,
            )
        return ParsedFrequency(
            category="flexible",
            slots=[],
            note="once daily, same time each day",
            stated_times=stated_times,
        )

    # 8. Unparseable frequency -> fail-safe unclear.
    return ParsedFrequency(category="unclear", stated_times=stated_times)


def check_allergies(
    medicines: list[Medicine],
    allergies: list[str],
) -> list[AllergyWarning]:
    """Check medicines against documented/user-entered allergies and drug classes."""
    warnings: list[AllergyWarning] = []
    seen: set[tuple[str, str, str]] = set()

    clean_allergies = [a.strip() for a in allergies if a and a.strip()]
    for allergy in clean_allergies:
        allergy_norm = _normalize_text(allergy)
        if allergy_norm in {"none", "nil", "no known allergies", "nka", "nkda"}:
            continue

        # Collect class members if the allergy matches a known drug class key.
        class_members: list[str] = []
        for class_key, members in DRUG_CLASS_MAP.items():
            if class_key in allergy_norm:
                class_members.extend(members)

        for med in medicines:
            med_norm = _normalize_drug_name(med.name)
            if not med_norm:
                continue

            if allergy_norm in med_norm or med_norm in allergy_norm:
                key = (allergy, med.name, "direct")
                if key not in seen:
                    seen.add(key)
                    warnings.append(
                        AllergyWarning(
                            allergy=allergy,
                            medicine_name=med.name,
                            match_type="direct",
                            message=f"ALLERGY ALERT: '{med.name}' matches documented allergy '{allergy}'.",
                        )
                    )
            elif any(member in med_norm for member in class_members):
                key = (allergy, med.name, "possible")
                if key not in seen:
                    seen.add(key)
                    warnings.append(
                        AllergyWarning(
                            allergy=allergy,
                            medicine_name=med.name,
                            match_type="possible",
                            message=(
                                f"POSSIBLE ALLERGY ALERT: '{med.name}' may belong to the '{allergy}' drug class. "
                                "Confirm with your doctor before taking."
                            ),
                        )
                    )

    return warnings


def check_conflicts(validated_meds: list[ValidatedMedicine]) -> list[ConflictWarning]:
    """Detect duplicate drug entries with differing doses, frequencies, or meal timings."""
    grouped: dict[str, list[ValidatedMedicine]] = {}
    for vm in validated_meds:
        if vm.status == UNVERIFIED_STATUS:
            continue
        grouped.setdefault(vm.normalized_name, []).append(vm)

    conflicts: list[ConflictWarning] = []
    for _, entries in grouped.items():
        if len(entries) < 2:
            continue

        reasons: list[str] = []
        doses = {_normalize_text(e.medicine.dose or "") for e in entries if e.medicine.dose}
        freqs = {
            _normalize_text(e.medicine.frequency_as_written or "")
            for e in entries
            if e.medicine.frequency_as_written
        }
        meals = {e.meal_condition for e in entries if e.meal_condition}

        if len(doses) > 1:
            reasons.append("different doses listed")
        if len(freqs) > 1:
            reasons.append("different frequencies listed")
        if len(meals) > 1:
            reasons.append("contradictory meal timing listed")

        if reasons:
            display_name = entries[0].medicine.name
            conflicts.append(
                ConflictWarning(
                    medicine_name=display_name,
                    reasons=reasons,
                    message=(
                        f"CONFLICT: '{display_name}' appears multiple times with "
                        f"{', '.join(reasons)}. Confirm with your doctor or pharmacist."
                    ),
                )
            )

    return conflicts


def validate_document(
    doc: Document,
    source_text: str,
    extra_allergies: Optional[list[str]] = None,
) -> ValidationResult:
    """Run all deterministic safety checks on an extracted Document."""
    medicines = doc.medicines or []
    validated: list[ValidatedMedicine] = []

    for med in medicines:
        norm_name = _normalize_drug_name(med.name)
        quote_ok = verify_source_quote(med.source_quote, source_text)
        parsed_freq = parse_frequency(med.frequency_as_written)
        meal_cond = parse_meal_timing(med.meal_timing, med.frequency_as_written)

        if not quote_ok:
            status: Literal[
                "verified",
                "unverified",
                "UNCLEAR - confirm with your doctor or pharmacist",
            ] = UNVERIFIED_STATUS
            exclude = True
        elif not med.dose or not med.dose.strip() or parsed_freq.category == "unclear":
            status = UNCLEAR_STATUS
            exclude = True
        else:
            status = VERIFIED_STATUS
            exclude = False

        validated.append(
            ValidatedMedicine(
                medicine=med,
                normalized_name=norm_name,
                status=status,
                exclude_from_schedule=exclude,
                parsed_frequency=parsed_freq,
                meal_condition=meal_cond,
            )
        )

    combined_allergies = list(doc.allergies or [])
    if extra_allergies:
        combined_allergies.extend(extra_allergies)

    allergy_warnings = check_allergies(medicines, combined_allergies)
    conflicts = check_conflicts(validated)

    return ValidationResult(
        validated_medicines=validated,
        allergy_warnings=allergy_warnings,
        conflicts=conflicts,
    )
