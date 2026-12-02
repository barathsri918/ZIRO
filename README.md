# Discharge Summary Explainer & Diet Planner

> **Disclaimer:** Informational only. Does not replace your doctor's or pharmacist's advice.

A safety-first clinical discharge assistant built with Python, Streamlit, `pdfplumber`, Pydantic v2, Google Gemini (`google-genai` SDK), and ReportLab.

---

## What It Does
- **In-memory ingestion:** Extracts text from uploaded PDFs (`pdfplumber`) or pasted text, halting immediately if the document is scanned, image-only, or unreadable (`< 200` chars or `< 50%` alphanumeric).
- **Verbatim structured extraction:** Uses Gemini (`temperature=0`, `response_schema=Document`) to extract diagnosis, procedures, allergies, medications (with exact `source_quote`), follow-up details, and document warning signs without guessing.
- **Deterministic safety validation & scheduling:** Pure Python verifies `source_quote` against the source text, parses clinical abbreviations (`OD`, `BD`, `TDS`, `QID`, `HS`, `SOS`/`PRN`, `1-0-1`, `AC`/`PC`), detects direct and class-based allergies, flags duplicate/conflicting entries, and builds a slot-based schedule (`Morning`, `Afternoon`, `Night`, `Flexible`, `As Needed`, `Unclear`).
- **Plain-language explanation & diet guidance:** Rewrites validated diagnosis and medicine purposes at a ~class-6 reading level in **English** or **Hindi**, generates allergy-aware diet dos/don'ts (`General guidance`), and keeps document red flags strictly separate from generic condition guidance.
- **Care Card PDF & Follow-up Reminder:** Generates a downloadable Devanagari-capable ReportLab PDF and a template-based WhatsApp/SMS follow-up reminder.

---

## Architecture

```text
[PDF / Pasted Text]
        │
        ▼
[1. agent/ingest.py] ──(unreadable / scanned)──► STOP & ask for clearer doc
        │ (ok)
        ▼
[2. agent/extract.py]  (Gemini Call 1: temp=0, Document schema, verbatim + source_quote)
        │
        ▼
[3. agent/validate.py] (Pure Python: source_quote check, freq/meal parser, allergy & conflict checks)
        │
        ▼
[4. agent/schedule.py] (Pure Python: Morning / Afternoon / Night / Flexible / As-needed / Unclear)
        │
        ├──► [5. agent/explain.py]  (Gemini Call 2: temp=0, validated fields only, EN/HI)
        ├──► [6. agent/diet.py]     (Gemini Call 3: temp=0, diet dos/don'ts + separated red flags)
        └──► [7. agent/reminder.py] (Pure Python template: WhatsApp/SMS follow-up)
        │
        ▼
[app.py (Streamlit UI)] ──► [agent/render_pdf.py (ReportLab + NotoSansDevanagari)]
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
- `GEMINI_MODEL`: The Gemini model ID to use (e.g., `gemini-2.5-flash`). Never hardcoded in source.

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
2. **Streamlit Cloud:** Select `app.py` as the entrypoint and add `GEMINI_API_KEY` and `GEMINI_MODEL` in **App Settings → Secrets**.
3. **Hugging Face Spaces:** Create a **Streamlit** Space, upload the repo, and set `GEMINI_API_KEY` and `GEMINI_MODEL` in **Settings → Variables and secrets**.

> **Important for Hosted Notifications:** Hugging Face Spaces and Streamlit Cloud have **ephemeral disks** — local SQLite files are wiped on restart/redeploy. For hosted notification scheduling, configure a managed **Postgres** database (`DATABASE_URL`, e.g. Supabase) and run either:
> - an always-on worker (`python -m agent.notifications.worker`), **or**
> - a scheduled cron trigger running `python -m agent.notifications.worker --once` on each invocation.

---

## Automated Appointment Notifications (`feature/notifications`)

### Three-Process Architecture (Database as Source of Truth)
1. **Streamlit UI (`app.py`):** Collects E.164 phone + versioned consent (`Patient Notification Settings`) and hosts the password-gated `Patient Notifications` dashboard.
2. **Worker (`python -m agent.notifications.worker`):** Atomically claims due `pending` rows (`status='sending'`), re-checks consent at send time, delivers via `MessageProvider` (`TwilioWhatsApp`, `TwilioSMS`, or `FakeProvider`), retries transient errors up to 3 times, and recovers rows stuck in `sending` after a crash. Use `--once` for cron triggers.
3. **Webhook API (`uvicorn agent.notifications.webhook:create_webhook_app --factory`):** FastAPI service handling Twilio delivery status callbacks (`delivered` is set **only** by verified callbacks) and inbound `STOP` opt-outs, validating `X-Twilio-Signature` on every request.

### Notification Environment Variables
- `NOTIFY_MODE`: `dry_run` (default — logs masked phone and sends nothing) | `sandbox` | `live`
- `DATABASE_URL`: `sqlite:///notifications.db` (default, WAL mode) or `postgresql://...`
- `DATA_ENCRYPTION_KEY`: Fernet key used to encrypt `phone_e164` at rest
- `DASHBOARD_PASSWORD`: Required to unlock the `Patient Notifications` tab (constant-time compare; fails closed if unset)
- `TEST_NUMBER_ALLOWLIST`: Comma-separated E.164 numbers permitted for `Send Test Message`
- `RETENTION_DAYS`: Default `90` days after appointment date
- `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `TWILIO_SMS_FROM`, `TWILIO_WA_TEMPLATE_EN`, `TWILIO_WA_TEMPLATE_HI`, `TWILIO_STATUS_CALLBACK_URL`

### Production Readiness Disclaimer (WhatsApp & Indian SMS)
- **This repository does not provide production WhatsApp or Indian SMS compliance out of the box.**
- **Sandbox success proves nothing about Indian SMS compliance.** Sending live SMS in India requires **DLT registration** (Entity ID registration, approved Sender ID/Header, and DLT-approved message templates).
- **WhatsApp production** outside an open 24-hour session requires **Meta/Twilio approved Content Templates** (`ContentSid` + variables) configured per language via `TWILIO_WA_TEMPLATE_EN` and `TWILIO_WA_TEMPLATE_HI`.

---

## Known Limitations
- **Scanned PDFs:** Image-only PDFs are intentionally rejected rather than OCR'd to avoid misreading drug names or doses.
- **Drug-class map:** `DRUG_CLASS_MAP` covers common classes (penicillins, cephalosporins, sulfa, NSAIDs, macrolides, fluoroquinolones, statins) and is not an exhaustive pharmacology database.
- **PDF Devanagari shaping:** ReportLab renders Devanagari glyphs via `NotoSansDevanagari-Regular.ttf` without missing-glyph boxes, though complex conjunct/matra reordering in `Paragraph` depends on ReportLab's HarfBuzz shaping configuration.
