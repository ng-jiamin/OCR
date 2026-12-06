from contextlib import closing
from datetime import date
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import re
import sqlite3
from threading import Lock

from flask import Flask, jsonify, redirect, request
from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

from receipt_parser import group_lines, parse_receipt

app = Flask(__name__, static_folder="web", static_url_path="/web")
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
app.config["RECEIPT_DB"] = Path(
    os.getenv("LOCALAPPDATA") or Path.home()
) / "GroceryReceipts" / "receipts.sqlite3"
LIVE_SERVER_ORIGINS = {"http://127.0.0.1:5500", "http://localhost:5500", "http://192.168.254.19:5500"}
reader_lock = Lock()
reader = None
RECEIPT_MARKER = re.compile(
    r"^\W*(?:receipt\b|sales receipt\b|customer copy\b|debit payment\b|"
    r"credit card\b|card payment\b|contactless\b|total savings\b)",
    re.IGNORECASE,
)
NON_RECEIPT_HEADING = re.compile(r"^\W*(?:menu|quotation|tax invoice|invoice|bank statement)\b", re.IGNORECASE)


class ReceiptPhotoError(ValueError):
    """The image needs to be replaced or rotated before scanning."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY,
    image_hash TEXT UNIQUE NOT NULL,
    purchase_date TEXT NOT NULL,
    source_name TEXT NOT NULL,
    paid_cents INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS receipts_by_date ON receipts(purchase_date);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL
);
"""


def connect_db():
    path = Path(app.config["RECEIPT_DB"])
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    return db


def iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Enter a valid date.")
    return date.fromisoformat(value).isoformat()


def valid_amount(value):
    return type(value) is int and 0 <= value <= 100_000_000


def read_image(data):
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as original:
        if original.width * original.height > 30_000_000:
            raise ValueError("Use an image under 30 megapixels.")
        image = ImageOps.exif_transpose(original).convert("RGB")
        if image.width > image.height:
            raise ReceiptPhotoError("This image is horizontal or sideways. Rotate or crop it to show the receipt upright in portrait.")
        image.thumbnail((3200, 4800))
        output = BytesIO()
        image.save(output, "PNG")
    return output.getvalue()


def detect_text(image):
    global reader
    import easyocr

    with reader_lock:
        if reader is None:
            reader = easyocr.Reader(["en"], gpu=False)
        return reader.readtext(image, detail=1)


def enhanced_image(image):
    with Image.open(BytesIO(image)) as source:
        grey = ImageOps.autocontrast(ImageOps.grayscale(source), cutoff=1)
        scale = max(1, min(2, 2200 / max(grey.size)))
        if scale > 1:
            grey = grey.resize(tuple(round(size * scale) for size in grey.size), Image.Resampling.LANCZOS)
        sharpened = grey.filter(ImageFilter.UnsharpMask(radius=1.5, percent=135, threshold=3))
        output = BytesIO()
        sharpened.save(output, "PNG")
        return output.getvalue()


def scan_candidate(detections, row_tolerance):
    lines = group_lines(detections, row_tolerance=row_tolerance)
    draft = parse_receipt(lines)
    names = [re.sub(r"[\W\d_]+", "", item["name"].casefold()) for item in draft["items"]]
    uncertain = False
    for _, text, confidence in detections:
        if confidence < 0.65:
            compact = re.sub(r"[\W\d_]+", "", text.casefold())
            if len(compact) >= 4 and any(len(name) >= 4 and (compact in name or name in compact) for name in names):
                uncertain = True
                break
    return draft, lines, uncertain


def scan_candidate_score(candidate):
    draft, _, uncertain = candidate
    items, paid = draft["items"], draft["paid_cents"]
    complete = bool(items and paid is not None)
    balanced = complete and sum(item["price_cents"] for item in items) == paid
    return balanced, complete, bool(draft["date"]), not uncertain, len(items)


def looks_like_receipt(draft, lines):
    if any(NON_RECEIPT_HEADING.match(line) for line in lines[:6]):
        return False

    paid = draft["paid_cents"] is not None
    dated = bool(draft["date"])
    items = bool(draft["items"])
    receipt_marker = any(RECEIPT_MARKER.match(line) for line in lines)

    # A store receipt can still be valid when OCR misses an item or a date.
    return (paid and dated and items) or (receipt_marker and (paid or dated) and (items or (paid and dated)))


def require_upright_receipt(image, draft, lines):
    if looks_like_receipt(draft, lines):
        return

    with Image.open(BytesIO(image)) as source:
        rotated = BytesIO()
        source.transpose(Image.Transpose.ROTATE_180).save(rotated, "PNG")
    detections = detect_text(rotated.getvalue())
    for tolerance in (0.45, 0.8):
        flipped, text, _ = scan_candidate(detections, tolerance)
        if looks_like_receipt(flipped, text):
            raise ReceiptPhotoError("This receipt looks upside down. Rotate it 180° and upload it again.")
    raise ReceiptPhotoError("This image does not look like a readable receipt. Upload an upright, clear photo showing the items and total.")


def review_scan(image):
    detections = detect_text(image)
    original = scan_candidate(detections, 0.45)
    best = original
    if scan_candidate_score(best)[:4] != (True, True, True, True):
        # A photograph can place the description and price at slightly different heights.
        grouped = scan_candidate(detections, 0.8)
        best = max(best, grouped, key=scan_candidate_score)

    retry = None
    if scan_candidate_score(best)[:4] != (True, True, True, True):
        try:
            enhanced = detect_text(enhanced_image(image))
            retry = max(
                scan_candidate(enhanced, 0.45),
                scan_candidate(enhanced, 0.8),
                key=scan_candidate_score,
            )
            best = max(best, retry, key=scan_candidate_score)
        except Exception:
            app.logger.warning("Enhanced receipt scan failed", exc_info=True)

    draft, lines, uncertain = best
    warnings = []
    balanced, complete, _, _, _ = scan_candidate_score(best)
    if not draft["items"]:
        warnings.append("No item prices were detected. Add the items from the photo before saving.")
    elif complete and not balanced:
        warnings.append("The detected item prices don't add up to the amount paid. Check for missed items, misreads or basket discounts.")
    if retry and original[0]["paid_cents"] is not None and retry[0]["paid_cents"] is not None:
        if original[0]["paid_cents"] != retry[0]["paid_cents"]:
            warnings.append("The scans disagreed on the amount paid. Check the printed total in the photo.")
    if uncertain:
        warnings.append("Some item text was hard to read. Check the item names against the photo.")
    return draft, lines, warnings


@app.after_request
def allow_live_server(response):
    if request.path.startswith("/api/"):
        response.vary.add("Origin")
        origin = request.headers.get("Origin")
        if origin in LIVE_SERVER_ORIGINS:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


@app.errorhandler(413)
def too_large(_error):
    return jsonify(error="Use a receipt image smaller than 12 MB."), 413


@app.get("/")
def index():
    return redirect("/web/index.html")


@app.post("/api/scan")
def scan():
    upload = request.files.get("image")
    if not upload or not upload.filename:
        return jsonify(error="Choose a receipt image."), 400
    data = upload.read()
    image_hash = sha256(data).hexdigest()
    with closing(connect_db()) as db:
        if db.execute("SELECT 1 FROM receipts WHERE image_hash = ?", (image_hash,)).fetchone():
            return jsonify(error="This image has already been saved."), 409

    try:
        image = read_image(data)
    except ReceiptPhotoError as error:
        return jsonify(error=str(error)), 400
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return jsonify(error="Use a readable JPG, PNG, or WebP image under 30 megapixels."), 400

    try:
        draft, lines, warnings = review_scan(image)
        require_upright_receipt(image, draft, lines)
    except ReceiptPhotoError as error:
        return jsonify(error=str(error)), 400
    except Exception:
        app.logger.exception("EasyOCR failed to scan an image")
        return jsonify(error="OCR failed. Check the Flask terminal for details, then retry."), 503

    return jsonify(
        **draft,
        scan_warnings=warnings,
        source_name=upload.filename[:255],
        image_hash=image_hash,
        raw_text="\n".join(lines),
    )


def valid_image_hash(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def receipt_fields(data, *, default_item_total=False):
    if not isinstance(data, dict):
        raise ValueError("Send a receipt as JSON.")
    try:
        purchase_date = iso_date(data.get("date"))
    except ValueError as error:
        raise ValueError("Enter the purchase date.") from error

    paid_cents = data.get("paid_cents")
    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 300:
        raise ValueError("Enter between 1 and 300 items.")

    rows = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each item needs a name and price.")
        name, price = item.get("name"), item.get("price_cents")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200 or not valid_amount(price):
            raise ValueError("Each item needs a name and a valid price.")
        rows.append((name.strip(), price))
    if default_item_total and paid_cents is None:
        paid_cents = sum(price for _, price in rows)
    if not valid_amount(paid_cents):
        raise ValueError("Enter a valid receipt total.")
    return purchase_date, paid_cents, rows


def insert_receipt_items(db, receipt_id, rows):
    db.executemany(
        "INSERT INTO items (receipt_id, name, price_cents) VALUES (?, ?, ?)",
        [(receipt_id, name, price) for name, price in rows],
    )


@app.post("/api/receipts")
def save_receipt():
    data = request.get_json(silent=True)
    manual = isinstance(data, dict) and "manual_id" in data
    try:
        purchase_date, paid_cents, rows = receipt_fields(data, default_item_total=manual)
    except ValueError as error:
        return jsonify(error=str(error)), 400

    if manual:
        manual_id = data["manual_id"]
        if not isinstance(manual_id, str) or not re.fullmatch(r"[a-f0-9]{32}", manual_id):
            return jsonify(error="Invalid manual entry. Open a new entry and try again."), 400
        # The same form submission keeps its identity if retried after a network error.
        image_hash = sha256(f"manual:{manual_id}".encode()).hexdigest()
        source_name = "Manual entry"
    else:
        image_hash = data.get("image_hash")
        source_name = data.get("source_name")
        if not valid_image_hash(image_hash):
            return jsonify(error="Scan a receipt first."), 400
        if not isinstance(source_name, str) or not 1 <= len(source_name) <= 255:
            return jsonify(error="Receipt filename is missing or too long."), 400

    with closing(connect_db()) as db, db:
        receipt = db.execute(
            """INSERT INTO receipts (image_hash, purchase_date, source_name, paid_cents)
               VALUES (?, ?, ?, ?) ON CONFLICT(image_hash) DO NOTHING""",
            (image_hash, purchase_date, source_name, paid_cents),
        )
        if receipt.rowcount == 0:
            if manual:
                return jsonify(error="This manual entry was already saved. You can edit it in Receipt history."), 409
            return jsonify(error="This image has already been saved."), 409
        insert_receipt_items(db, receipt.lastrowid, rows)
    return jsonify(id=receipt.lastrowid), 201


@app.put("/api/receipts/<int:receipt_id>")
def update_receipt(receipt_id):
    data = request.get_json(silent=True)
    try:
        purchase_date, paid_cents, rows = receipt_fields(data)
    except ValueError as error:
        return jsonify(error=str(error)), 400

    image_hash = data.get("image_hash")
    if not valid_image_hash(image_hash):
        return jsonify(error="Invalid receipt selection."), 400
    if not 0 < receipt_id < 2**63:
        return jsonify(error="This receipt is no longer available."), 404

    with closing(connect_db()) as db, db:
        # The hash protects against a stale edit if SQLite reuses an ID.
        receipt = db.execute(
            """UPDATE receipts SET purchase_date = ?, paid_cents = ?
               WHERE id = ? AND image_hash = ?""",
            (purchase_date, paid_cents, receipt_id, image_hash),
        )
        if receipt.rowcount == 0:
            return jsonify(error="This receipt is no longer available."), 404
        db.execute("DELETE FROM items WHERE receipt_id = ?", (receipt_id,))
        insert_receipt_items(db, receipt_id, rows)
    return jsonify(id=receipt_id)


@app.delete("/api/receipts")
def delete_receipts():
    data = request.get_json(silent=True)
    selected = data.get("receipts") if isinstance(data, dict) else None
    if not isinstance(selected, list) or not selected:
        return jsonify(error="Select at least one receipt to delete."), 400

    keys = []
    for receipt in selected:
        if not isinstance(receipt, dict):
            return jsonify(error="Invalid receipt selection."), 400
        receipt_id = receipt.get("id")
        image_hash = receipt.get("image_hash")
        if (type(receipt_id) is not int or not 0 < receipt_id < 2**63
                or not valid_image_hash(image_hash)):
            return jsonify(error="Invalid receipt selection."), 400
        keys.append((receipt_id, image_hash))

    # Match the image as well as the ID because SQLite can reuse deleted row IDs.
    with closing(connect_db()) as db, db:
        db.executemany(
            """DELETE FROM items WHERE receipt_id IN (
                   SELECT id FROM receipts WHERE id = ? AND image_hash = ?
               )""",
            keys,
        )
        deleted = db.executemany(
            "DELETE FROM receipts WHERE id = ? AND image_hash = ?", keys
        ).rowcount
    return jsonify(deleted=deleted)


@app.get("/api/receipts")
def list_receipts():
    try:
        start = iso_date(request.args["start"]) if request.args.get("start") else "0001-01-01"
        end = iso_date(request.args["end"]) if request.args.get("end") else "9999-12-31"
        if start > end:
            raise ValueError
    except ValueError:
        return jsonify(error="Enter a valid date range."), 400

    month = date.today().strftime("%Y-%m")
    with closing(connect_db()) as db:
        month_total = db.execute(
            "SELECT COALESCE(SUM(paid_cents), 0) FROM receipts WHERE substr(purchase_date, 1, 7) = ?",
            (month,),
        ).fetchone()[0]
        result = db.execute(
            """SELECT r.id, r.image_hash, r.purchase_date, r.source_name, r.paid_cents,
                      i.name, i.price_cents
               FROM receipts r JOIN items i ON i.receipt_id = r.id
               WHERE r.purchase_date BETWEEN ? AND ?
               ORDER BY r.purchase_date DESC, r.id DESC, i.id""",
            (start, end),
        )
        receipts = {}
        for row in result:
            receipt = receipts.setdefault(row["id"], {
                "id": row["id"],
                "image_hash": row["image_hash"],
                "date": row["purchase_date"],
                "source_name": row["source_name"],
                "paid_cents": row["paid_cents"],
                "items": [],
            })
            receipt["items"].append({"name": row["name"], "price_cents": row["price_cents"]})

    return jsonify(
        month=month,
        month_total=month_total,
        range_total=sum(receipt["paid_cents"] for receipt in receipts.values()),
        receipts=list(receipts.values()),
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
