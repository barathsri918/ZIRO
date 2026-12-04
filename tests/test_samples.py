"""Integration tests for the 7 synthetic discharge summary samples."""

from pathlib import Path

from agent.diet import DietAndRedFlags
from agent.explain import MedicineExplanation, PlainLanguageExplanation
from agent.ingest import ingest_document
from agent.reminder import generate_follow_up_reminder
from agent.render_pdf import render_care_card_pdf
from agent.schedule import build_schedule
from agent.schemas import Document, Medicine
from agent.validate import UNCLEAR_STATUS, validate_document

SAMPLES_DIR = Path(__file__).parent / "samples"


def test_case_01_clean_typed():
    text = (SAMPLES_DIR / "sample_01_clean_typed.txt").read_text(encoding="utf-8")
    ing = ingest_document(pasted_text=text)
    assert ing.status == "ok"

    doc = Document(
        diagnosis="Acute Community-Acquired Pneumonia",
        allergies=["No known drug allergies"],
        medicines=[
            Medicine(
                name="Tab Azithromycin",
                dose="500 mg",
                frequency_as_written="once daily",
                meal_timing="after food",
                duration="5 days",
                source_quote="Tab Azithromycin 500 mg once daily after food for 5 days",
            ),
            Medicine(
                name="Tab Paracetamol",
                dose="500 mg",
                frequency_as_written="when needed",
                source_quote="Tab Paracetamol 500 mg when needed for fever",
            ),
        ],
        follow_up_date="20-12-2026",
        follow_up_department="Medicine OPD",
        warning_signs_in_document=[
            "Return immediately if fever persists beyond 3 days or breathing difficulty worsens."
        ],
    )
    val = validate_document(doc, ing.text)
    sched = build_schedule(val)
    rem = generate_follow_up_reminder(
        follow_up_date=doc.follow_up_date,
        follow_up_department=doc.follow_up_department,
        language="English",
    )
    assert len(val.allergy_warnings) == 0
    assert len(sched.flexible) == 1
    assert len(sched.as_needed) == 1
    assert rem.generated and "20 Dec 2026" in (rem.reminder_text or "")


def test_case_02_heavy_abbreviations():
    text = (SAMPLES_DIR / "sample_02_heavy_abbreviations.txt").read_text(encoding="utf-8")
    ing = ingest_document(pasted_text=text)
    assert ing.status == "ok"

    doc = Document(
        diagnosis="Type 2 Diabetes Mellitus with Dyslipidemia and Insomnia",
        medicines=[
            Medicine(
                name="Tab Metformin",
                dose="500 mg",
                frequency_as_written="1-0-1",
                meal_timing="PC",
                duration="30 days",
                source_quote="Tab Metformin 500 mg 1-0-1 PC for 30 days",
            ),
            Medicine(
                name="Tab Pantoprazole",
                dose="40 mg",
                frequency_as_written="OD",
                meal_timing="AC",
                duration="14 days",
                source_quote="Tab Pantoprazole 40 mg OD AC for 14 days",
            ),
            Medicine(
                name="Tab Atorvastatin",
                dose="10 mg",
                frequency_as_written="HS",
                duration="30 days",
                source_quote="Tab Atorvastatin 10 mg HS for 30 days",
            ),
            Medicine(
                name="Tab Paracetamol",
                dose="650 mg",
                frequency_as_written="BD",
                meal_timing="PC",
                duration="3 days",
                source_quote="Tab Paracetamol 650 mg BD PC for 3 days",
            ),
        ],
        follow_up_date="05-01-2027",
        follow_up_department="Endocrinology OPD",
    )
    val = validate_document(doc, ing.text)
    sched = build_schedule(val)
    assert len(sched.morning) == 2
    assert len(sched.afternoon) == 0
    assert len(sched.night) == 3
    assert len(sched.flexible) == 1
    assert sched.flexible[0].meal_condition == "before food"


def test_case_03_hindi_output_and_pdf():
    text = (SAMPLES_DIR / "sample_03_hindi_case.txt").read_text(encoding="utf-8")
    ing = ingest_document(pasted_text=text)
    assert ing.status == "ok"

    doc = Document(
        diagnosis="Uncomplicated Essential Hypertension",
        procedures=["Routine ECG monitoring"],
        medicines=[
            Medicine(
                name="Tab Amlodipine",
                dose="5 mg",
                frequency_as_written="OD",
                meal_timing="after food",
                duration="30 days",
                source_quote="Tab Amlodipine 5 mg OD after food for 30 days",
            ),
            Medicine(
                name="Tab Telmisartan",
                dose="40 mg",
                frequency_as_written="1-0-0",
                meal_timing="PC",
                duration="30 days",
                source_quote="Tab Telmisartan 40 mg 1-0-0 PC for 30 days",
            ),
        ],
        follow_up_date="10-01-2027",
        follow_up_department="Cardiology OPD",
        warning_signs_in_document=["Severe headache, chest pain, or blurred vision."],
    )
    val = validate_document(doc, ing.text)
    sched = build_schedule(val)
    exp = PlainLanguageExplanation(
        language="Hindi",
        diagnosis_plain="आपको उच्च रक्तचाप (हाई बीपी) की समस्या है।",
        medicine_purposes=[
            MedicineExplanation(name="Tab Amlodipine", purpose="रक्तचाप को नियंत्रित रखने के लिए।"),
            MedicineExplanation(name="Tab Telmisartan", purpose="रक्तचाप कम करने के लिए।"),
        ],
    )
    diet = DietAndRedFlags(
        dos=["कम नमक वाला घर का बना भोजन खाएं"],
        donts=["अचार और अधिक नमक वाले खाद्य पदार्थ से बचें"],
        red_flags_from_document=doc.warning_signs_in_document or [],
        red_flags_general=["चक्कर आना"],
    )
    pdf_bytes = render_care_card_pdf(
        doc=doc, validation=val, schedule=sched, explanation=exp, diet_red_flags=diet
    )
    rem = generate_follow_up_reminder(
        follow_up_date=doc.follow_up_date,
        follow_up_department=doc.follow_up_department,
        language="Hindi",
    )
    assert pdf_bytes.startswith(b"%PDF")
    assert rem.generated and "10 Jan 2027" in (rem.reminder_text or "")


def test_case_04_allergy_conflict():
    text = (SAMPLES_DIR / "sample_04_allergy_conflict.txt").read_text(encoding="utf-8")
    ing = ingest_document(pasted_text=text)
    assert ing.status == "ok"

    doc = Document(
        diagnosis="Acute Bacterial Sinusitis",
        allergies=["Penicillin"],
        medicines=[
            Medicine(
                name="Tab Amoxicillin",
                dose="500 mg",
                frequency_as_written="TDS",
                meal_timing="after food",
                duration="7 days",
                source_quote="Tab Amoxicillin 500 mg TDS after food for 7 days",
            ),
            Medicine(
                name="Nasal Spray Xylometazoline",
                dose="2 drops",
                frequency_as_written="BD",
                duration="5 days",
                source_quote="Nasal Spray Xylometazoline 2 drops BD for 5 days",
            ),
        ],
    )
    val = validate_document(doc, ing.text)
    assert len(val.allergy_warnings) == 1
    assert val.allergy_warnings[0].match_type == "possible"
    assert "Amoxicillin" in val.allergy_warnings[0].medicine_name


def test_case_05_missing_dose_failsafe():
    text = (SAMPLES_DIR / "sample_05_missing_dose.txt").read_text(encoding="utf-8")
    ing = ingest_document(pasted_text=text)
    assert ing.status == "ok"

    doc = Document(
        diagnosis="Acute Gastritis",
        medicines=[
            Medicine(
                name="Tab Omeprazole",
                dose=None,
                frequency_as_written="BD",
                meal_timing="before food",
                duration="14 days",
                source_quote="Tab Omeprazole BD before food for 14 days",
            ),
            Medicine(
                name="Syrup Sucralfate",
                dose="10 ml",
                frequency_as_written="TDS",
                meal_timing="AC",
                duration="14 days",
                source_quote="Syrup Sucralfate 10 ml TDS AC for 14 days",
            ),
        ],
    )
    val = validate_document(doc, ing.text)
    sched = build_schedule(val)
    assert val.validated_medicines[0].status == UNCLEAR_STATUS
    assert len(sched.unclear) == 1
    assert sched.unclear[0].name == "Tab Omeprazole"
    assert len(sched.morning) == 1 and sched.morning[0].name == "Syrup Sucralfate"


def test_case_06_scanned_image_only_pdf():
    pdf_bytes = (SAMPLES_DIR / "sample_06_scanned_image_only.pdf").read_bytes()
    ing = ingest_document(pdf_bytes=pdf_bytes)
    assert ing.status == "scanned_or_unreadable"


def test_ingest_rejects_both_pdf_and_text():
    pdf_bytes = (SAMPLES_DIR / "sample_06_scanned_image_only.pdf").read_bytes()
    ing = ingest_document(pdf_bytes=pdf_bytes, pasted_text="Some pasted discharge summary text")
    assert ing.status == "scanned_or_unreadable"
    assert "not both" in (ing.message or "").lower()


def test_case_07_conflicting_timing():
    text = (SAMPLES_DIR / "sample_07_conflicting_timing.txt").read_text(encoding="utf-8")
    ing = ingest_document(pasted_text=text)
    assert ing.status == "ok"

    doc = Document(
        diagnosis="Type 2 Diabetes Mellitus",
        medicines=[
            Medicine(
                name="Tab Metformin",
                dose="500 mg",
                frequency_as_written="BD",
                meal_timing="AC",
                duration="30 days",
                source_quote="Tab Metformin 500 mg BD AC for 30 days",
            ),
            Medicine(
                name="Tab Metformin",
                dose="500 mg",
                frequency_as_written="OD",
                meal_timing="PC",
                duration="30 days",
                source_quote="Tab Metformin 500 mg OD PC for 30 days",
            ),
        ],
        follow_up_date=None,
    )
    val = validate_document(doc, ing.text)
    rem = generate_follow_up_reminder(
        follow_up_date=doc.follow_up_date,
        follow_up_department=doc.follow_up_department,
    )
    assert len(val.conflicts) == 1
    assert "different frequencies listed" in val.conflicts[0].reasons
    assert "contradictory meal timing listed" in val.conflicts[0].reasons
    assert not rem.generated


def test_single_call_analyze_strips_unverified_and_calls_llm_once():
    from unittest.mock import patch
    from agent.analyze import CombinedLLMOutput, analyze_discharge_summary
    from agent.diet import DietLLMOutput

    source = (SAMPLES_DIR / "sample_01_clean_typed.txt").read_text(encoding="utf-8")
    fake_output = CombinedLLMOutput(
        document=Document(
            diagnosis="Acute Community-Acquired Pneumonia",
            medicines=[
                Medicine(
                    name="Tab Azithromycin",
                    dose="500 mg",
                    frequency_as_written="once daily",
                    meal_timing="after food",
                    duration="5 days",
                    source_quote="Tab Azithromycin 500 mg once daily after food for 5 days",
                ),
                Medicine(
                    name="Tab Hallucinated",
                    dose="10 mg",
                    frequency_as_written="OD",
                    source_quote="Not in the document at all",
                ),
            ],
            warning_signs_in_document=["Fever persists beyond 3 days"],
        ),
        explanation=PlainLanguageExplanation(
            language="English",
            diagnosis_plain="You have a lung infection.",
            medicine_purposes=[
                MedicineExplanation(name="Tab Azithromycin", purpose="ask your doctor what this is for"),
                MedicineExplanation(name="Tab Hallucinated", purpose="Should be stripped"),
            ],
        ),
        diet=DietLLMOutput(
            dos=["Drink warm fluids"],
            donts=["Avoid cold drinks"],
            general_warning_signs=["Severe chest pain"],
        ),
    )

    with patch("agent.analyze.call_llm_structured", return_value=fake_output) as mock_call:
        res = analyze_discharge_summary(source, language="English")

    assert mock_call.call_count == 1
    assert len(res.schedule.flexible) == 1
    assert len(res.schedule.unverified) == 1
    assert [m.name for m in res.explanation.medicine_purposes] == ["Tab Azithromycin"]
    assert res.diet_red_flags.red_flags_from_document == ["Fever persists beyond 3 days"]
    assert res.diet_red_flags.red_flags_general == ["Severe chest pain"]


def test_gemini_structured_caller_and_retry_failure():
    from unittest.mock import MagicMock, patch
    import pytest
    from agent._llm import LLMCallError, call_llm_structured

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(
        text='{"diagnosis": "Viral Fever", "procedures": null, "allergies": null, "medicines": null, "follow_up_date": null, "follow_up_department": null, "warning_signs_in_document": null}'
    )
    with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "gemini-2.5-flash", "GROQ_API_KEY": ""}):
        with patch("agent._llm.genai.Client", return_value=mock_client):
            doc = call_llm_structured(
                system_instruction="Extract",
                user_prompt="Text",
                schema=Document,
            )
    assert doc.diagnosis == "Viral Fever"

    # Malformed JSON retries once and raises LLMCallError cleanly.
    mock_client.models.generate_content.reset_mock()
    mock_client.models.generate_content.return_value = MagicMock(text="not-json")
    with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "gemini-2.5-flash", "GROQ_API_KEY": ""}):
        with patch("agent._llm.genai.Client", return_value=mock_client):
            with pytest.raises(LLMCallError):
                call_llm_structured(
                    system_instruction="Extract",
                    user_prompt="Text",
                    schema=Document,
                )
    assert mock_client.models.generate_content.call_count == 2


def test_missing_meal_instruction_explicitly_displayed_in_pdf():
    from agent.render_pdf import _format_item_line
    from agent.schedule import ScheduleItem

    item = ScheduleItem(name="Tab Paracetamol", dose="500 mg", meal_condition=None, status="verified")
    assert "Not specified in discharge summary" in _format_item_line(item)
