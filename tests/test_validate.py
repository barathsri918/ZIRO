"""Unit tests for Stage 3 deterministic validation rules."""

from agent.schemas import Document, Medicine
from agent.validate import (
    UNCLEAR_STATUS,
    UNVERIFIED_STATUS,
    VERIFIED_STATUS,
    parse_frequency,
    parse_meal_timing,
    validate_document,
)


def _med(
    name: str = "Tab Paracetamol",
    dose: str | None = "500 mg",
    freq: str | None = "BD",
    meal: str | None = None,
    quote: str | None = None,
) -> Medicine:
    return Medicine(
        name=name,
        dose=dose,
        frequency_as_written=freq,
        meal_timing=meal,
        source_quote=quote if quote is not None else f"{name} {dose or ''} {freq or ''}".strip(),
    )


def test_source_quote_verified_with_whitespace_and_case_normalization():
    source = "Discharge Meds:\n  Tab   Paracetamol   500 mg   BD  after food"
    doc = Document(
        medicines=[
            _med(
                name="Tab Paracetamol",
                dose="500 mg",
                freq="BD",
                quote="tab paracetamol 500 mg bd",
            )
        ]
    )
    res = validate_document(doc, source)
    assert res.validated_medicines[0].status == VERIFIED_STATUS
    assert res.validated_medicines[0].exclude_from_schedule is False


def test_missing_source_quote_marks_unverified_and_excludes():
    source = "Discharge Meds: Tab Paracetamol 500 mg BD"
    doc = Document(
        medicines=[
            _med(
                name="Tab Aspirin",
                dose="75 mg",
                freq="OD",
                quote="Tab Aspirin 75 mg OD",
            )
        ]
    )
    res = validate_document(doc, source)
    assert res.validated_medicines[0].status == UNVERIFIED_STATUS
    assert res.validated_medicines[0].exclude_from_schedule is True


def test_frequency_abbreviations_and_slots():
    bd = parse_frequency("BD")
    assert bd.category == "scheduled"
    assert bd.slots == ["morning", "night"]

    tds = parse_frequency("TDS")
    assert tds.category == "scheduled"
    assert tds.slots == ["morning", "afternoon", "night"]

    hs = parse_frequency("HS")
    assert hs.category == "scheduled"
    assert hs.slots == ["night"]

    sos = parse_frequency("SOS")
    assert sos.category == "as_needed"
    assert sos.slots == []
    assert sos.note == "only when needed"

    prn = parse_frequency("PRN")
    assert prn.category == "as_needed"
    assert prn.slots == []

    od = parse_frequency("OD")
    assert od.category == "flexible"
    assert od.note == "once daily, same time each day"

    qid = parse_frequency("QID")
    assert qid.category == "flexible"
    assert qid.pharmacist_flag == "confirm timings with pharmacist"


def test_explicit_dash_patterns_and_stated_times():
    p1 = parse_frequency("1-0-1")
    assert p1.category == "scheduled"
    assert p1.slots == ["morning", "night"]

    p2 = parse_frequency("1-1-1")
    assert p2.slots == ["morning", "afternoon", "night"]

    p3 = parse_frequency("0-0-1")
    assert p3.slots == ["night"]

    p_time = parse_frequency("OD at 8 AM")
    assert p_time.stated_times == ["8 AM"]


def test_meal_timing_ac_and_pc():
    assert parse_meal_timing("AC") == "before food"
    assert parse_meal_timing("PC") == "after food"
    assert parse_meal_timing(None, "1-0-1 PC") == "after food"
    assert parse_meal_timing("before food") == "before food"


def test_failsafe_missing_dose_or_unparseable_frequency():
    source = "Tab Metformin BD\nTab Unknown 10 mg every blue moon"
    doc = Document(
        medicines=[
            _med(name="Tab Metformin", dose=None, freq="BD", quote="Tab Metformin BD"),
            _med(name="Tab Unknown", dose="10 mg", freq="every blue moon", quote="Tab Unknown 10 mg every blue moon"),
        ]
    )
    res = validate_document(doc, source)
    assert res.validated_medicines[0].status == UNCLEAR_STATUS
    assert res.validated_medicines[0].exclude_from_schedule is True
    assert res.validated_medicines[1].status == UNCLEAR_STATUS
    assert res.validated_medicines[1].exclude_from_schedule is True


def test_allergy_direct_and_class_based_possible_match():
    source = "Tab Amoxicillin 500 mg TDS\nTab Ibuprofen 400 mg SOS"
    doc = Document(
        allergies=["Penicillin", "Ibuprofen"],
        medicines=[
            _med(name="Tab Amoxicillin", dose="500 mg", freq="TDS", quote="Tab Amoxicillin 500 mg TDS"),
            _med(name="Tab Ibuprofen", dose="400 mg", freq="SOS", quote="Tab Ibuprofen 400 mg SOS"),
        ],
    )
    res = validate_document(doc, source)
    types_by_med = {w.medicine_name: w.match_type for w in res.allergy_warnings}
    assert types_by_med["Tab Amoxicillin"] == "possible"
    assert types_by_med["Tab Ibuprofen"] == "direct"


def test_conflict_detection_dose_frequency_and_meal_timing():
    source = (
        "Tab Metformin 500 mg BD AC\n"
        "Tab Metformin 1000 mg OD PC"
    )
    doc = Document(
        medicines=[
            _med(name="Tab Metformin", dose="500 mg", freq="BD", meal="AC", quote="Tab Metformin 500 mg BD AC"),
            _med(name="Tab Metformin", dose="1000 mg", freq="OD", meal="PC", quote="Tab Metformin 1000 mg OD PC"),
        ]
    )
    res = validate_document(doc, source)
    assert len(res.conflicts) == 1
    reasons = res.conflicts[0].reasons
    assert "different doses listed" in reasons
    assert "different frequencies listed" in reasons
    assert "contradictory meal timing listed" in reasons
