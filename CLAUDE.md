# Receipt scanner project instructions

## Stack and entry points

- Use Python 3.11 or 3.12 from the project root. Install `requirements/ocr.txt` for local CPU OCR. Vercel installs `requirements.txt` and sends analysis to the worker defined in `Dockerfile.ocr`.
- `ai/ocr/receipt_scanner.py` exposes `scan_receipt(image_bytes)` and the `python -m ai.ocr.receipt_scanner` CLI. Both end at OCR.
- `notebooks/ocr.ipynb` shows aligned OCR evidence and uses the same GPT-6 Luna receipt pipeline as the web app. Set the receipt in the **Image input** cell.
- `backend/main.py` configures FastAPI and serves the Vietnamese workspace from `frontend/`. `backend/receipt_routes.py` exposes the receipt API, `backend/receipts.py` runs the AI pipeline, and `backend/db.py` persists results in Supabase PostgreSQL. Schema migrations live in `supabase/migrations/`.
- `ai/persona/spending.py` ranks positive net category totals for the spending profile. Its GPT-6 Luna request uses `ai/openai_responses.py` and passes only the top category labels and shares.
- `frontend/assets/spending.js` coordinates the spending period and loading state. `spending-charts.js` uses one signed scale for spending and refunds.
- `frontend/account.html` contains the signed-out and member account layouts. `frontend/assets/account.js` renders profile, VietQR, connections, and incoming requests with the existing account APIs.

## Code conventions

- Follow the existing `snake_case` module and function names, type annotations, and `TypedDict` schemas for structured results. Internal helpers use a leading underscore.
- The scanner returns structured statuses for invalid images and retakes. Engine failures raise `OCRRuntimeError`. Jev request and response failures raise `JevError`.
- Keep OCR bounding boxes in Paddle's orientation-corrected coordinate frame. Preserve the verbatim text, stable box IDs, and reading order through evidence validation.
- Validate evidence spans locally before normalization. Keep reconciliation in `Decimal` and retain the printed total. Use explicit evidence for the payable currency.
- Configure `OPENAI_API_KEY` for receipt extraction and `TYPESAFE_API_KEY` for Jev spending tags. Set `RECEIPT_EXTRACTION_PROVIDER=legacy_jev` for temporary rollback. Keep credentials out of source and test fixtures.

## Run and test

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/ocr.txt
.\.venv\Scripts\python.exe -m ai.ocr.receipt_scanner .\example.jpg --rows-only
.\.venv\Scripts\python.exe -m unittest discover -s test
```

- Use `test/test_receipt_*.py` for the existing `unittest` suites. Scanner tests mock OCR predictions, and Jev and tagging tests mock external requests.
- The first scan of a readable image may download OCR models. See `README.md` for optional Jupyter installation and notebook startup.
- Start the web app with `python -m uvicorn backend.main:app`. See the web app section in `README.md` for database setup and browser tests.
