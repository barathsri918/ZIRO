# Discharge Summary Explainer & Diet Planner

> **Disclaimer:** Informational only. Does not replace your doctor's or pharmacist's advice.

A safety-first clinical discharge assistant built with Python, Streamlit, `pdfplumber`, Pydantic v2, Google Gemini (`google-genai` SDK), and ReportLab.

---

## What It Does
- **In-memory ingestion:** Extracts text from uploaded PDFs (`pdfplumber`) or pasted text, halting immediately if the document is scanned, image-only, or unreadable (`< 200` chars or `< 50%` alphanumeric).
- **Single-call structured extraction, explanation & diet:** Uses Google Gemini (`temperature=0`, `response_schema=CombinedLLMOutput`) in `agent/analyze.py` to extract diagnosis, procedures, allergies, medications (with exact `source_quote`), plain-language explanation (EN/HI), and diet dos/don'ts without guessing.
- **Deterministic safety validation & scheduling:** Pure Python (`agent/validate.py`, `agent/schedule.py`) verifies `source_quote` against the source text, parses clinical abbreviations (`OD`, `BD`, `TDS`, `QID`, `HS`, `SOS`/`PRN`, `1-0-1`, `AC`/`PC`), detects direct and class-based allergies, flags duplicate/conflicting entries, and builds a slot-based schedule (`Morning`, `Afternoon`, `Night`, `Flexible`, `As Needed`, `Unclear`).
- **Source & Extracted Facts Review:** Displays extracted fields and `source_quote`s for patient/caregiver confirmation before downloading or sharing the Care Card.
- **Care Card PDF, Reminder & Sharing:** Generates a downloadable Devanagari-capable ReportLab PDF (`agent/render_pdf.py`), a template-based follow-up reminder (`agent/reminder.py`), automated text-only WhatsApp follow-up scheduling (`agent/reminder_scheduler.py`), and temporary access-controlled WhatsApp/SMS PDF sharing (`agent/share.py`).

---

## Architecture

```text
[PDF / Pasted Text]
        │
        ▼
[1. agent/ingest.py] ──(unreadable / scanned)──► STOP & ask for clearer doc
        │ (ok)
        ▼
[2. agent/analyze.py] (1 Gemini Call via agent/_llm.py: temp=0, CombinedLLMOutput schema)
        │
        ├──► [3. agent/validate.py] (Pure Python: source_quote check, freq/meal parser, allergy & conflict checks)
        ├──► [4. agent/schedule.py] (Pure Python: Morning / Afternoon / Night / Flexible / As-needed / Unclear)
        └──► [5. agent/reminder.py] (Pure Python template: WhatsApp/SMS follow-up)
        │
        ▼
[app.py (Streamlit UI + Facts Review)]
        ├──► [agent/render_pdf.py (ReportLab + NotoSansDevanagari)]
        ├──► [agent/share.py (In-memory temp token server + Twilio WhatsApp/SMS)]
        └──► [agent/reminder_scheduler.py (APScheduler + SQLite text-only WhatsApp reminders)]
```

---

## Safety Design: Why Code Builds the Schedule, Not the LLM
1. **The LLM only extracts and rewords:** It never decides dosing times, never resolves conflicts, and never overrides missing data.
2. **Source-quote grounding:** Every extracted medicine must include an exact contiguous `source_quote`. `validate.py` normalizes whitespace/case and verifies it exists in the source text; otherwise the medicine is marked `unverified` and excluded from the schedule.
3. **No invented clock times:** `BD` maps to `Morning + Night`; `TDS` maps to `Morning + Afternoon + Night`; `OD` without a stated time goes to `Flexible` (`"once daily, same time each day"`); `QID` without stated times flags `"confirm timings with pharmacist"`.
4. **Allergy & conflict checks:** Direct and drug-class matches (e.g., `Penicillin` → `Amoxicillin`) trigger hard red banners (`possible` for class-based). Duplicate drugs with differing doses, frequencies, or meal timings are flagged for clinician review without choosing one.
5. **Privacy:** Uploaded PDFs and pasted text are processed strictly in memory (`io.BytesIO`) and never logged or written to disk.

---

## Fail-Safe Walkthrough
When a medication is missing its `dose` or has a `null`/unparseable `frequency_as_written`:
1. `validate_document()` sets its status to `"UNCLEAR - confirm with your doctor or pharmacist"` and `exclude_from_schedule=True`.
2. `build_schedule()` places it in `schedule.unclear` instead of `morning`, `afternoon`, `night`, `flexible`, or `as_needed`.
3. Both `app.py` and `render_pdf.py` render it in a highlighted yellow warning section (`Unclear - Confirm with your doctor or pharmacist`) while still rendering the rest of the care card normally.

---

## Environment Variables
Set these in your shell or a local `.env` file (never commit `.env`):
- `GEMINI_API_KEY`: Your Google Gemini API key.
- `GEMINI_MODEL`: The Gemini model ID to use (defaults to `gemini-2.5-flash` if unset). Never hardcoded in source.

---

## Run Locally
```powershell
python -m pip install -r requirements.txt
streamlit run app.py
```

---

## Run Tests
```powershell
python -m pytest -v
```
- `tests/test_validate.py`: Unit tests for every deterministic validation and frequency-parsing rule.
- `tests/test_samples.py`: Integration tests over the 7 synthetic discharge summaries in `tests/samples/`.
- `tests/test_share.py`: Unit tests for temporary PDF token sharing and Twilio WhatsApp/SMS helpers.
- `tests/test_reminder_scheduler.py`: Unit tests for SQLite-backed APScheduler follow-up reminder scheduling.

---


## Expected vs Actual Output (7 Synthetic Test Cases)

| Case | Sample File | Expected Behavior | Actual Observed Result (`pytest -v`) |
| :--- | :--- | :--- | :--- |
| 1. Clean typed | `sample_01_clean_typed.txt` | Ingest `ok`; `OD` -> flexible, `when needed` -> `as_needed`; reminder formatted `20 Dec 2026`. | **PASSED** (`ok`, 1 flexible, 1 as-needed, reminder `20 Dec 2026`) |
| 2. Heavy abbreviations | `sample_02_heavy_abbreviations.txt` | `1-0-1 PC` -> Morning+Night after food; `OD AC` -> flexible before food; `HS` -> Night; `BD PC` -> Morning+Night. | **PASSED** (2 morning, 0 afternoon, 3 night, 1 flexible `before food`) |
| 3. Hindi output + PDF | `sample_03_hindi_case.txt` | Hindi explanation/diet/reminder + valid ReportLab PDF with `NotoSansDevanagari`. | **PASSED** (valid `%PDF` bytes, Hindi reminder `10 Jan 2027`) |
| 4. Allergy conflict | `sample_04_allergy_conflict.txt` | `Penicillin` allergy vs `Tab Amoxicillin` triggers `possible` allergy warning. | **PASSED** (1 allergy warning, `match_type='possible'`) |
| 5. Missing dose (fail-safe) | `sample_05_missing_dose.txt` | `Tab Omeprazole` (no dose) -> `UNCLEAR`, excluded from schedule, rest of card renders. | **PASSED** (`UNCLEAR` status, 1 unclear, `Syrup Sucralfate` in morning) |
| 6. Scanned/blurry PDF | `sample_06_scanned_image_only.pdf` | Image-only PDF returns `scanned_or_unreadable` and stops before LLM. | **PASSED** (`status == 'scanned_or_unreadable'`) |
| 7. Conflicting timing | `sample_07_conflicting_timing.txt` | Duplicate `Tab Metformin` (`BD AC` vs `OD PC`) flagged as conflict; `None` follow-up generates no reminder. | **PASSED** (1 conflict with frequency + meal reasons; `generated=False`) |

---

## Deployment (Streamlit Cloud / Hugging Face Spaces)
1. Push the repository (including `assets/fonts/NotoSansDevanagari-Regular.ttf` and `requirements.txt`).
2. **Streamlit Cloud:** Select `app.py` as the entrypoint and add `GEMINI_API_KEY` and `GEMINI_MODEL` (plus Twilio & `PUBLIC_BASE_URL` if sharing PDFs) in **App Settings → Secrets**.
3. **Hugging Face Spaces:** Create a **Streamlit** Space, upload the repo, and set the secrets in **Settings → Variables and secrets**.

---

## Share Generated Care Card via WhatsApp / SMS
Immediately below **Download Care Card PDF**, hospital staff can share the **exact same generated PDF bytes** with explicit patient consent:
- **WhatsApp:** Attaches the generated PDF via Twilio WhatsApp `media_url` using a temporary, token-protected in-memory link (`GET /care-card/{token}`). Supports Twilio WhatsApp Sandbox (`TWILIO_WHATSAPP_FROM=whatsapp:+14155238886`).
- **SMS:** Sends the temporary, expiring download link via Twilio SMS (never a local file path or permanent URL).
- **Environment variables for sharing:**
  - `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`
  - `TWILIO_WHATSAPP_FROM` (e.g. `whatsapp:+14155238886`)
  - `TWILIO_WHATSAPP_TEMPLATE_SID` (optional Twilio Content Template SID for business-initiated WhatsApp reminders)
  - `TWILIO_SMS_FROM`
  - `PUBLIC_BASE_URL` (public HTTPS URL forwarding to `SHARE_SERVER_PORT`, default `8000`, e.g. via ngrok during local testing)
  - `PDF_LINK_TTL_SECONDS` (default `900`, i.e., 15 minutes)
  - `REMINDER_DB_PATH` (optional SQLite path for `agent/reminder_scheduler.py`, default `data/follow_up_reminders.db`)

---

## Known Limitations
- **Scanned PDFs:** Image-only PDFs are intentionally rejected rather than OCR'd to avoid misreading drug names or doses.
- **Drug-class map:** `DRUG_CLASS_MAP` covers common classes (penicillins, cephalosporins, sulfa, NSAIDs, macrolides, fluoroquinolones, statins) and is not an exhaustive pharmacology database.
- **PDF Devanagari shaping:** ReportLab renders Devanagari glyphs via `NotoSansDevanagari-Regular.ttf` without missing-glyph boxes, though complex conjunct/matra reordering in `Paragraph` depends on ReportLab's HarfBuzz shaping configuration.
