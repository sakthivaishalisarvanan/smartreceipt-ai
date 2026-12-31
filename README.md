# SmartReceipt AI — India GST Expense Tracker

A local-first MVP for freelancers and small businesses to upload receipts, extract invoice information, review GST components, manage expenses, and export records to CSV.

## Features

- Responsive dashboard with expense totals and category breakdown
- JPG, PNG, WEBP and PDF receipt upload (12 MB maximum)
- Tesseract OCR for image receipts; PDF OCR through Poppler + `pdf2image`
- Optional OpenAI structured extraction using `OPENAI_API_KEY`
- GSTIN, taxable value, CGST, SGST, IGST, cess and invoice total fields
- Manual create/edit/delete, search and filters
- Exact-file duplicate detection
- CSV export suitable for spreadsheet workflows
- SQLite persistence and Docker deployment

## Run locally (Windows, macOS or Linux)

1. Install Python 3.11+.
2. Install the Tesseract OCR engine and ensure `tesseract` is on PATH.
   - Windows: install the Tesseract OCR Windows build and add its install folder to PATH.
   - macOS: `brew install tesseract`
   - Ubuntu/Debian: `sudo apt-get install tesseract-ocr`
3. Create and activate a virtual environment:

   ```bash
   python -m venv .venv
   # Windows PowerShell: .venv\Scripts\Activate.ps1
   # macOS/Linux: source .venv/bin/activate
   ```

4. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

5. Optional AI extraction: copy `.env.example` to `.env`, set `OPENAI_API_KEY`, then export the variables into your shell (or use a dotenv runner). The application automatically loads `.env` when present.
6. Start the server from the project root:

   ```bash
   uvicorn app.main:app --reload
   ```

7. Open http://127.0.0.1:8000

## Run with Docker

```bash
cp .env.example .env
# Optional: edit .env and add OPENAI_API_KEY
docker compose up --build
```

Open http://localhost:8000. Uploaded files and the SQLite database persist in `./data`.

## API overview

- `GET /api/health` — service status
- `GET /api/summary` — totals and category aggregates
- `GET /api/expenses` — list, with optional `q`, `category`, `month` filters
- `POST /api/receipts/upload` — multipart upload field named `file`
- `POST /api/expenses` — create an expense JSON record
- `PUT /api/expenses/{id}` — update an expense
- `DELETE /api/expenses/{id}` — delete an expense and its uploaded file
- `GET /api/export.csv` — export all expense records

Interactive API docs: http://127.0.0.1:8000/docs

## Important limitations before production

This is a functional MVP, not a GST filing or accounting compliance product. OCR/LLM output can be wrong and must be reviewed against the source invoice. GSTIN format checking is currently a pattern check, not a full checksum or GST portal verification. The app does not determine ITC eligibility, reconcile GSTR-2B, submit returns, or provide tax advice. It currently has no user authentication or tenant isolation; do not expose it to the public internet or store confidential business invoices in a shared deployment until authentication, authorization, encryption, backups, audit logs, retention controls and security review are implemented. CSV export is provided; direct accounting API sync is not yet implemented.

## Project structure

```text
smartreceipt-ai/
├── app/
│   ├── main.py
│   └── static/
│       ├── index.html
│       ├── styles.css
│       └── app.js
├── data/
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
└── README.md
```


Windows OCR: the app auto-detects `C:\Program Files\Tesseract-OCR\tesseract.exe` if Tesseract is not on PATH. Restart the server after updating.
