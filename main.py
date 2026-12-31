from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import hashlib
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "smartreceipt.db"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="SmartReceipt AI", version="1.0.0", description="GST-aware receipt and expense tracker for India")

CATEGORIES = ["Travel", "Food & Meals", "Office Supplies", "Software & Subscriptions", "Utilities", "Rent", "Professional Services", "Inventory / Purchases", "Marketing", "Other"]


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            merchant TEXT NOT NULL DEFAULT 'Unknown merchant',
            invoice_number TEXT,
            invoice_date TEXT,
            category TEXT NOT NULL DEFAULT 'Other',
            description TEXT,
            gstin TEXT,
            subtotal REAL NOT NULL DEFAULT 0,
            cgst REAL NOT NULL DEFAULT 0,
            sgst REAL NOT NULL DEFAULT 0,
            igst REAL NOT NULL DEFAULT 0,
            cess REAL NOT NULL DEFAULT 0,
            total REAL NOT NULL DEFAULT 0,
            tax_rate REAL NOT NULL DEFAULT 0,
            currency TEXT NOT NULL DEFAULT 'INR',
            source_file TEXT,
            file_hash TEXT,
            raw_text TEXT,
            created_at TEXT NOT NULL
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(invoice_date)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_hash ON expenses(file_hash)")


init_db()


class ExpenseUpdate(BaseModel):
    merchant: str = Field(min_length=1, max_length=200)
    invoice_number: str | None = None
    invoice_date: str | None = None
    category: str = "Other"
    description: str | None = None
    gstin: str | None = None
    subtotal: float = 0
    cgst: float = 0
    sgst: float = 0
    igst: float = 0
    cess: float = 0
    total: float = 0
    tax_rate: float = 0


def money(value: Any) -> float:
    try:
        return round(float(str(value).replace(",", "").replace("₹", "").strip()), 2)
    except (ValueError, TypeError):
        return 0.0


def basic_extract(text: str) -> dict[str, Any]:
    """Heuristic extraction for common Indian GST invoices; verify all OCR values."""
    cleaned = text.replace("\x0c", "\n")
    lines = [re.sub(r"\s+", " ", x).strip(" |") for x in cleaned.splitlines() if x.strip()]
    gstin_match = re.search(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", cleaned.upper())

    def labelled(pattern: str) -> str:
        m = re.search(pattern, cleaned, re.I | re.M)
        return m.group(1).strip(" :-") if m else ""

    invoice_number = labelled(r"(?:invoice\s*(?:no\.?|number|#)|bill\s*(?:no\.?|number|#))\s*[:#-]?\s*([A-Z0-9][A-Z0-9/_.-]{2,})")
    date_value = labelled(r"(?:invoice\s*date|bill\s*date|date)\s*[:#-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})")
    if not date_value:
        dm = re.search(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})\b", cleaned)
        date_value = dm.group(1) if dm else date.today().isoformat()

    def amount_for(labels: str) -> float:
        m = re.search(rf"(?:{labels})\s*[:=|₹ ]+\s*(?:INR\s*)?([\d,]+(?:\.\d{{1,2}})?)", cleaned, re.I | re.M)
        return money(m.group(1)) if m else 0.0

    subtotal = amount_for(r"taxable\s*value|sub\s*total|subtotal")
    cgst = amount_for(r"CGST(?:\s*@\s*\d+(?:\.\d+)?\s*%?)?")
    sgst = amount_for(r"SGST(?:\s*@\s*\d+(?:\.\d+)?\s*%?)?")
    igst = amount_for(r"IGST(?:\s*@\s*\d+(?:\.\d+)?\s*%?)?")
    cess = amount_for(r"CESS")
    total = amount_for(r"grand\s*total|total\s*amount|amount\s*payable|net\s*payable|total")
    merchant = "Unknown merchant"
    for line in lines[:8]:
        low = line.lower()
        if any(word in low for word in ("gstin", "invoice", "original copy")) or re.search(r"\d{2}[A-Z]{5}\d{4}[A-Z]", line.upper()):
            continue
        if len(re.sub(r"[^A-Za-z]", "", line)) >= 4:
            merchant = line[:200]
            break
    if not subtotal and total:
        subtotal = max(0, total-cgst-sgst-igst-cess)
    if not total and (subtotal or cgst or sgst or igst or cess):
        total = subtotal+cgst+sgst+igst+cess
    rate_match = re.search(r"(?:GST|CGST|SGST|IGST)\s*@?\s*(\d+(?:\.\d+)?)\s*%", cleaned, re.I)
    return {"merchant":merchant,"invoice_number":invoice_number,"invoice_date":normalize_date(date_value),"category":guess_category(cleaned),"description":"Extracted from uploaded receipt. Please verify.","gstin":gstin_match.group(0) if gstin_match else "","subtotal":subtotal,"cgst":cgst,"sgst":sgst,"igst":igst,"cess":cess,"total":total,"tax_rate":money(rate_match.group(1)) if rate_match else 0}


def normalize_date(value: str) -> str:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    return date.today().isoformat()


def guess_category(text: str) -> str:
    t = text.lower()
    rules = {
        "Travel": ["uber", "ola", "railway", "flight", "hotel", "taxi", "irctc"],
        "Food & Meals": ["restaurant", "cafe", "food", "swiggy", "zomato"],
        "Office Supplies": ["stationery", "printer", "paper", "office mart"],
        "Software & Subscriptions": ["subscription", "software", "aws", "google cloud", "microsoft"],
        "Utilities": ["electricity", "water bill", "internet", "broadband"],
        "Rent": ["rent receipt", "monthly rent"],
        "Inventory / Purchases": ["wholesale", "goods", "materials", "purchase invoice"],
        "Marketing": ["advertising", "meta ads", "google ads"],
    }
    for category, words in rules.items():
        if any(word in t for word in words):
            return category
    return "Other"


def extract_text(path: Path, content_type: str) -> str:
    try:
        import pytesseract
        from PIL import Image
        # Auto-detect the standard Windows install when Tesseract is not on PATH.
        if os.name == "nt" and not shutil.which("tesseract"):
            for candidate in (Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"), Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe")):
                if candidate.exists():
                    pytesseract.pytesseract.tesseract_cmd = str(candidate)
                    break
        if content_type == "application/pdf" or path.suffix.lower() == ".pdf":
            try:
                from pdf2image import convert_from_path
                pages = convert_from_path(str(path), dpi=200)
                return "\n".join(pytesseract.image_to_string(p) for p in pages)
            except Exception as exc:
                raise RuntimeError("PDF OCR requires Poppler and pdf2image. Install Poppler and add pdf2image to requirements, or upload an image.") from exc
        with Image.open(path) as image:
            return pytesseract.image_to_string(image)
    except ImportError as exc:
        raise RuntimeError("OCR dependencies are missing. Install Tesseract OCR and the Python requirements.") from exc


def ai_extract(text: str) -> dict[str, Any] | None:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    try:
        from openai import OpenAI
        client = OpenAI(api_key=key)
        response = client.chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": "Extract Indian invoice data. Return JSON only with keys merchant, invoice_number, invoice_date (YYYY-MM-DD), category, description, gstin, subtotal, cgst, sgst, igst, cess, total, tax_rate. Use numeric amounts in INR. Do not invent missing values; use empty strings or 0. Category must be one of: " + ", ".join(CATEGORIES) + "."},
                {"role": "user", "content": text[:16000]},
            ],
            temperature=0,
        )
        data = json.loads(response.choices[0].message.content or "{}")
        return data
    except Exception:
        return None


def serialize(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result.pop("raw_text", None)
    result.pop("file_hash", None)
    return result


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "SmartReceipt AI", "ai_enabled": bool(os.getenv("OPENAI_API_KEY"))}


@app.get("/api/expenses")
def list_expenses(q: str = "", category: str = "", month: str = ""):
    sql = "SELECT * FROM expenses WHERE 1=1"
    args: list[Any] = []
    if q:
        sql += " AND (merchant LIKE ? OR invoice_number LIKE ? OR gstin LIKE ? OR description LIKE ?)"
        args.extend([f"%{q}%"] * 4)
    if category:
        sql += " AND category = ?"
        args.append(category)
    if month:
        sql += " AND substr(invoice_date,1,7) = ?"
        args.append(month)
    sql += " ORDER BY COALESCE(invoice_date, created_at) DESC, id DESC"
    with db() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [serialize(row) for row in rows]


@app.get("/api/summary")
def summary():
    with db() as conn:
        totals = conn.execute("SELECT COUNT(*) count, COALESCE(SUM(total),0) total, COALESCE(SUM(cgst+sgst+igst+cess),0) tax FROM expenses").fetchone()
        groups = conn.execute("SELECT category, COALESCE(SUM(total),0) total FROM expenses GROUP BY category ORDER BY total DESC").fetchall()
        recent = conn.execute("SELECT COALESCE(SUM(total),0) total FROM expenses WHERE substr(invoice_date,1,7)=?", (date.today().strftime("%Y-%m"),)).fetchone()
    return {"count": totals["count"], "total": round(totals["total"], 2), "tax": round(totals["tax"], 2), "this_month": round(recent["total"], 2), "by_category": [dict(x) for x in groups]}


@app.post("/api/receipts/upload")
async def upload_receipt(file: UploadFile = File(...)):
    allowed = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf"}
    suffix = Path(file.filename or "receipt").suffix.lower()
    content_type = file.content_type or ""
    if content_type not in allowed and suffix not in {".jpg", ".jpeg", ".png", ".webp", ".pdf"}:
        raise HTTPException(400, "Upload a JPG, PNG, WEBP or PDF receipt.")
    data = await file.read()
    if len(data) > 12 * 1024 * 1024:
        raise HTTPException(413, "File is too large. Maximum size is 12 MB.")
    digest = hashlib.sha256(data).hexdigest()
    with db() as conn:
        existing = conn.execute("SELECT id FROM expenses WHERE file_hash=?", (digest,)).fetchone()
    if existing:
        raise HTTPException(409, f"This exact file was already uploaded as expense #{existing['id']}.")
    extension = suffix if suffix in {".jpg", ".jpeg", ".png", ".webp", ".pdf"} else allowed.get(content_type, ".bin")
    filename = f"{digest[:16]}{extension}"
    path = UPLOAD_DIR / filename
    path.write_bytes(data)
    try:
        text = extract_text(path, content_type)
    except RuntimeError as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(422, str(exc))
    if not text.strip():
        text = ""
    ai_data = ai_extract(text)
    extracted = ai_data or basic_extract(text)
    extracted.setdefault("merchant", "Unknown merchant")
    extracted.setdefault("category", "Other")
    extracted["category"] = extracted.get("category") if extracted.get("category") in CATEGORIES else "Other"
    extracted["invoice_date"] = normalize_date(str(extracted.get("invoice_date") or date.today().isoformat()))
    for key in ("subtotal", "cgst", "sgst", "igst", "cess", "total", "tax_rate"):
        extracted[key] = money(extracted.get(key))
    with db() as conn:
        cur = conn.execute("""INSERT INTO expenses (merchant,invoice_number,invoice_date,category,description,gstin,subtotal,cgst,sgst,igst,cess,total,tax_rate,source_file,file_hash,raw_text,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            str(extracted.get("merchant") or "Unknown merchant")[:200], str(extracted.get("invoice_number") or ""), extracted["invoice_date"], extracted["category"],
            str(extracted.get("description") or "")[:1000], str(extracted.get("gstin") or "").upper(), extracted["subtotal"], extracted["cgst"], extracted["sgst"], extracted["igst"], extracted["cess"], extracted["total"], extracted["tax_rate"], filename, digest, text[:20000], datetime.utcnow().isoformat(timespec="seconds") + "Z"))
        row = conn.execute("SELECT * FROM expenses WHERE id=?", (cur.lastrowid,)).fetchone()
    return {"expense": serialize(row), "ocr_text_found": bool(text.strip()), "extraction_mode": "AI" if ai_data else "OCR + rules", "review_required": True}


@app.post("/api/expenses")
def create_expense(expense: ExpenseUpdate):
    data = expense.model_dump()
    data["category"] = data["category"] if data["category"] in CATEGORIES else "Other"
    data["invoice_date"] = normalize_date(data.get("invoice_date") or date.today().isoformat())
    with db() as conn:
        cur = conn.execute("""INSERT INTO expenses (merchant,invoice_number,invoice_date,category,description,gstin,subtotal,cgst,sgst,igst,cess,total,tax_rate,created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (*[data[k] for k in ["merchant","invoice_number","invoice_date","category","description","gstin","subtotal","cgst","sgst","igst","cess","total","tax_rate"]], datetime.utcnow().isoformat(timespec="seconds") + "Z"))
        row = conn.execute("SELECT * FROM expenses WHERE id=?", (cur.lastrowid,)).fetchone()
    return serialize(row)


@app.put("/api/expenses/{expense_id}")
def update_expense(expense_id: int, expense: ExpenseUpdate):
    data = expense.model_dump()
    data["category"] = data["category"] if data["category"] in CATEGORIES else "Other"
    data["invoice_date"] = normalize_date(data.get("invoice_date") or date.today().isoformat())
    with db() as conn:
        exists = conn.execute("SELECT id FROM expenses WHERE id=?", (expense_id,)).fetchone()
        if not exists:
            raise HTTPException(404, "Expense not found")
        conn.execute("""UPDATE expenses SET merchant=?,invoice_number=?,invoice_date=?,category=?,description=?,gstin=?,subtotal=?,cgst=?,sgst=?,igst=?,cess=?,total=?,tax_rate=? WHERE id=?""", (*[data[k] for k in ["merchant","invoice_number","invoice_date","category","description","gstin","subtotal","cgst","sgst","igst","cess","total","tax_rate"]], expense_id))
        row = conn.execute("SELECT * FROM expenses WHERE id=?", (expense_id,)).fetchone()
    return serialize(row)


@app.delete("/api/expenses/{expense_id}")
def delete_expense(expense_id: int):
    with db() as conn:
        row = conn.execute("SELECT source_file FROM expenses WHERE id=?", (expense_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Expense not found")
        conn.execute("DELETE FROM expenses WHERE id=?", (expense_id,))
    if row["source_file"]:
        (UPLOAD_DIR / row["source_file"]).unlink(missing_ok=True)
    return {"deleted": True}


@app.get("/api/expenses/{expense_id}/receipt")
def get_receipt(expense_id: int):
    with db() as conn:
        row = conn.execute("SELECT source_file FROM expenses WHERE id=?", (expense_id,)).fetchone()
    if not row or not row["source_file"]:
        raise HTTPException(404, "Receipt file not available")
    path = UPLOAD_DIR / row["source_file"]
    if not path.exists():
        raise HTTPException(404, "Receipt file not found")
    return FileResponse(path)


@app.get("/api/export.csv")
def export_csv():
    with db() as conn:
        rows = conn.execute("SELECT merchant,invoice_number,invoice_date,category,gstin,subtotal,cgst,sgst,igst,cess,total,tax_rate,description FROM expenses ORDER BY invoice_date DESC").fetchall()
    output = io.StringIO()
    fields = ["merchant","invoice_number","invoice_date","category","gstin","subtotal","cgst","sgst","igst","cess","total","tax_rate","description"]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    writer.writerows([dict(row) for row in rows])
    payload = "\ufeff" + output.getvalue()
    return StreamingResponse(io.BytesIO(payload.encode("utf-8")), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=smartreceipt-expenses.csv"})


app.mount("/", StaticFiles(directory=BASE_DIR / "app" / "static", html=True), name="static")
