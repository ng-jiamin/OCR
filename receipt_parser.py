import re
from datetime import date, datetime
from decimal import Decimal
from statistics import median

AMOUNT = re.compile(
    r"(?<![\w.,])(?P<minus>-)?\s*(?:€\s*|EUR\s+)?"
    r"(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})"
    r"(?P<trailing_minus>-)?(?![\d.,])",
    re.IGNORECASE,
)
NUMERIC_DATE = re.compile(
    r"\b(?:(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"
    r"|(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2}))\b"
)
NAMED_DATE = re.compile(
    r"^(?:date\s*:?\s*)?(\d{1,2})\s+"
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+(\d{4})$",
    re.IGNORECASE,
)
QUANTITY = re.compile(r"^\d+(?:[.,]\d+)?\s*(?:(?:kg|g|ml|l)\b|[x×]\s*\d)", re.IGNORECASE)
CARD_PAYMENT = re.compile(r"^(?:(?:debit|credit)\s+(?:card(?:\s+payment)?|payment)|card payment)$", re.IGNORECASE)
TOTAL = re.compile(
    r"^(?:grand total|amount (?:paid|due)|total(?: to pay| paid| due)?)(?:\s+EUR|€)?[\s:€]*$",
    re.IGNORECASE,
)
SUMMARY = re.compile(
    r"^(?:sub[\s-]*total|total|amount (?:paid|due)|grand total|basket|order|"
    r"VAT|tax|cash|card|visa|mastercard|change|payment|balance|"
    r"receipt|transaction|loyalty|points|rounding|you saved|savings total)\b",
    re.IGNORECASE,
)
DISCOUNT = re.compile(
    r"^(?:discount|coupon|offer|savings?|promo(?:tion)?|multibuy|"
    r"l[i1l]d[l1i]\s+plus\s+(?:coupons?|offers?|savings?|discounts?)|"
    r"mnm\b.*\bfor|"
    r"(?:clubcard|nectar|member|loyalty)\s+(?:saving[s]?|discount))\b",
    re.IGNORECASE,
)


def group_lines(detections, *, row_tolerance=0.45):
    """Join EasyOCR boxes across each printed row."""
    boxes = []
    for corners, text, _confidence in detections:
        xs, ys = zip(*corners)
        boxes.append(((min(ys) + max(ys)) / 2, min(xs), max(ys) - min(ys), text))
    if not boxes:
        return []

    tolerance = max(3, median(box[2] for box in boxes) * row_tolerance)
    rows = []
    for center_y, left, _height, text in sorted(boxes):
        if not rows or center_y - rows[-1][0] > tolerance:
            rows.append((center_y, []))
        rows[-1][1].append((left, text))
    return [" ".join(text for _, text in sorted(row)) for _, row in rows]


def find_date(lines):
    # A labelled date takes priority over unlabelled numbers elsewhere.
    for line in sorted(lines, key=lambda text: not bool(re.match(r"^date\b", text, re.I))):
        for match in NUMERIC_DATE.finditer(line):
            year, month, day, uk_day, uk_month, uk_year = match.groups()
            if not year:
                day, month, year = uk_day, uk_month, uk_year
                if len(year) == 2:
                    year = "20" + year
            try:
                return date(int(year), int(month), int(day)).isoformat()
            except ValueError:
                continue
        named = NAMED_DATE.fullmatch(line)
        if named:
            day, month, year = named.groups()
            try:
                return datetime.strptime(f"{day} {month[:3]} {year}", "%d %b %Y").date().isoformat()
            except ValueError:
                continue
    return ""


def amount_cents(amount):
    return int(Decimal(amount["number"].replace(",", "")) * 100)


SPLIT_AMOUNT = re.compile(r"^(?P<label>.*?)\s+(?P<whole>-?\s*\d{1,4})\s+(?P<cents>\d{2})(?P<minus>-?)$")


def normalize_prices(line):
    # A two-digit decimal fraction distinguishes cents from a thousands group.
    line = re.sub(r"(?<=\d)\s*[.,]\s*(?=\d{2}(?![\d.,]))", ".", line)
    split = SPLIT_AMOUNT.fullmatch(line)
    if split and (
        TOTAL.fullmatch(split["label"]) or CARD_PAYMENT.fullmatch(split["label"])
        or (DISCOUNT.match(split["label"]) and not AMOUNT.search(split["label"]))
    ):
        return f'{split["label"]} {split["whole"].replace(" ", "")}.{split["cents"]}{split["minus"]}'
    return line


def parse_receipt(lines):
    lines = [line.replace("−", "-").strip() for line in lines if line.strip()]
    items = []
    paid_cents = None
    total_rank = 0
    pending_name = ""
    previous_item = None
    in_summary = False
    pending_total = ""
    card_payments = []

    for line in lines:
        line = normalize_prices(line)
        if QUANTITY.match(line):
            continue
        amounts = list(AMOUNT.finditer(line))
        amount = amounts[-1] if amounts else None
        if amount and not re.fullmatch(r"\s*(?:[A-Z*])?\s*", line[amount.end():]):
            amount = None
        label = line[:amount.start()].strip(" :€") if amount else line
        if NUMERIC_DATE.search(line) or NAMED_DATE.fullmatch(line):
            pending_name = ""
            previous_item = None
            continue

        cents = amount_cents(amount) if amount else None
        if not label and pending_total:
            label = pending_total
        pending_total = ""
        is_discount = bool(DISCOUNT.match(label))
        if not in_summary and not is_discount and not SUMMARY.match(label) and cents is not None and len(amounts) >= 2:
            original = amounts[-2]
            marker = line[original.end():amount.start()].strip()
            item_name = line[:original.start()].strip(" :€")
            if any(char.isalpha() for char in item_name):
                if DISCOUNT.fullmatch(marker) or (
                    not marker and (amount["minus"] or amount["trailing_minus"])
                ):
                    discount = cents
                    cents = amount_cents(original) - discount
                    if cents >= 0:
                        previous_item = {"name": item_name, "price_cents": cents}
                        items.append(previous_item)
                        pending_name = ""
                        continue
        negative = bool(amount and (amount["minus"] or amount["trailing_minus"]))

        if TOTAL.fullmatch(label):
            if cents is not None and not negative:
                rank = 2 if label.lower().startswith(("amount paid", "total paid")) else 1
                if rank >= total_rank:
                    paid_cents, total_rank = cents, rank
            if cents is None:
                pending_total = label
            in_summary = True
        elif CARD_PAYMENT.fullmatch(label):
            if in_summary and cents is not None and not negative:
                card_payments.append(cents)
        elif SUMMARY.match(label):
            if re.match(r"^(?:sub[\s-]*total|total|basket|order|grand total)\b", label, re.I):
                in_summary = True
        elif not in_summary and (is_discount or (negative and not label)):
            if previous_item is not None and cents is not None and cents <= previous_item["price_cents"]:
                previous_item["price_cents"] -= cents
                continue
        elif not in_summary and cents is not None and not negative:
            if len(amounts) >= 2 and not line[amounts[-2].end():amount.start()].strip():
                label = line[:amounts[-2].start()].strip(" :€")
            if not label and not pending_name:
                # A price-only quantity detail can sit between an item and its offers.
                continue
            name = label or pending_name
            if any(char.isalpha() for char in name):
                previous_item = {"name": name, "price_cents": cents}
                items.append(previous_item)
                pending_name = ""
                continue
        elif not in_summary and not amounts and any(char.isalpha() for char in label):
            pending_name = label
            previous_item = None
            continue

        pending_name = ""
        previous_item = None

    if paid_cents is None and len(card_payments) == 1:
        paid_cents = card_payments[0]
    return {"date": find_date(lines), "items": items, "paid_cents": paid_cents}
