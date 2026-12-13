"""Import NSE's published corporate-actions CSV into the canonical event model.

The adapter consumes a CSV downloaded by the user from the NSE corporate-actions
page. It deliberately does not scrape undocumented endpoints or fetch files.
"""
import csv
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from indian_equity_ai.reference.corporate_actions import CorporateAction

NSE_CORPORATE_ACTIONS_URL = (
    "https://www.nseindia.in/companies-listing/corporate-filings-actions"
)
NSE_DATA_PORTAL_URL = "https://data.nseindia.com/corporate-actions"
NSE_SOURCE = "NSE corporate actions CSV export"

_CANONICAL_FIELDS = [
    "symbol", "series", "isin", "action_type", "ex_date", "announcement_date",
    "record_date", "shares_per_old_share", "cash_amount", "purpose",
    "source", "source_url", "retrieved_on",
]


@dataclass(frozen=True, slots=True)
class ImportResult:
    actions: list[CorporateAction]
    skipped_rows: int
    duplicate_rows: int
    warnings: list[str]


def _header_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _field(row: dict[str, str], *names: str) -> str:
    normalized = {_header_key(key): (value or "").strip() for key, value in row.items()}
    for name in names:
        value = normalized.get(_header_key(name), "")
        if value:
            return value
    return ""


def _parse_date(value: str) -> date | None:
    value = value.strip()
    if not value or value in {"-", "--", "NA", "N/A"}:
        return None
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    # Older NSE CSV exports may serialize Excel dates as day numbers.
    if re.fullmatch(r"\d{5}(?:\.0+)?", value):
        return date(1899, 12, 30) + timedelta(days=int(float(value)))
    raise ValueError(f"Unsupported NSE date value: {value!r}")


def _decimal(value: str) -> Decimal | None:
    cleaned = value.replace(",", "").strip()
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _parse_purpose(purpose: str) -> tuple[str, Decimal | None, Decimal | None]:
    text = purpose.strip()
    upper = text.upper()

    if "BONUS" in upper:
        ratio = re.search(r"BONUS\s+(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", upper)
        if ratio:
            bonus_shares = Decimal(ratio.group(1))
            existing_shares = Decimal(ratio.group(2))
            if existing_shares > 0:
                return "bonus", Decimal(1) + bonus_shares / existing_shares, None
        return "other", None, None

    if "SPLIT" in upper or "SUB-DIVISION" in upper or "SUBDIVISION" in upper:
        face_values = re.search(
            r"FROM\s*(?:RS\.?|RE\.?)?\s*([\d,.]+).*?"
            r"TO\s*(?:RS\.?|RE\.?)?\s*([\d,.]+)",
            upper,
        )
        if face_values:
            old_value = _decimal(face_values.group(1))
            new_value = _decimal(face_values.group(2))
            if old_value is not None and new_value is not None and new_value > 0:
                return "split", old_value / new_value, None
        return "other", None, None

    if "DIVIDEND" in upper:
        amount = re.search(
            r"(?:RS\.?|RE\.?)\s*([\d,.]+)\s*(?:PER\s+SHARE)?", upper
        )
        return "dividend", None, _decimal(amount.group(1)) if amount else None

    if "RIGHT" in upper:
        return "rights", None, None
    # NSE descriptions use both "Buyback" and "Buy Back"/"Buy-Back".
    if re.search(r"BUY\s*[- ]?\s*BACK", upper):
        return "buyback", None, None
    if "INTEREST" in upper:
        return "interest", None, None
    return "other", None, None


def read_nse_corporate_actions_csv(
    path: Path,
    retrieved_on: date | None = None,
    source_url: str = NSE_CORPORATE_ACTIONS_URL,
) -> ImportResult:
    """Normalize an NSE corporate-actions export; skip rows without an ex-date.

    Expected exchange columns include Symbol, Company Name, Series, Purpose,
    Face Value, Ex-Date, Record Date and book-closure dates. Header matching is
    case/punctuation insensitive. Rows are deduplicated by canonical event ID.
    """
    actions: list[CorporateAction] = []
    warnings: list[str] = []
    skipped = 0
    duplicates = 0
    seen: set[str] = set()
    retrieval_date = retrieved_on or date.today()

    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("NSE corporate-actions CSV has no header row")
        headers = {_header_key(name) for name in reader.fieldnames}
        if not ({"symbol", "securitysymbol"} & headers):
            raise ValueError("NSE CSV is missing a Symbol column")
        if "purpose" not in headers:
            raise ValueError("NSE CSV is missing a Purpose column")
        if not ({"exdate", "exdt"} & headers):
            raise ValueError("NSE CSV is missing an Ex-Date column")

        for line_number, row in enumerate(reader, start=2):
            symbol = _field(row, "Symbol", "Security Symbol").upper()
            series = _field(row, "Series", "Security Series").upper() or None
            purpose = _field(row, "Purpose")
            try:
                ex_date = _parse_date(_field(row, "Ex-Date", "ExDate", "Ex Dt"))
                if not symbol or ex_date is None:
                    skipped += 1
                    warnings.append(f"Line {line_number}: missing symbol or ex-date")
                    continue
                action_type, ratio, cash = _parse_purpose(purpose)
                action = CorporateAction(
                    symbol=symbol,
                    series=series,
                    action_type=action_type,
                    ex_date=ex_date,
                    record_date=_parse_date(_field(row, "Record Date", "RecordDate")),
                    shares_per_old_share=ratio,
                    cash_amount=cash,
                    purpose=purpose,
                    source=NSE_SOURCE,
                    source_url=source_url,
                    retrieved_on=retrieval_date,
                )
            except ValueError as exc:
                skipped += 1
                warnings.append(f"Line {line_number}: {exc}")
                continue
            if action.event_id in seen:
                duplicates += 1
                continue
            seen.add(action.event_id)
            actions.append(action)

    return ImportResult(actions, skipped, duplicates, warnings)


def write_canonical_corporate_actions_csv(
    actions: list[CorporateAction], path: Path
) -> None:
    """Write normalized events in the project's canonical CSV interchange format."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CANONICAL_FIELDS)
        writer.writeheader()
        for action in actions:
            writer.writerow({
                "symbol": action.symbol,
                "series": action.series or "",
                "isin": action.isin or "",
                "action_type": action.action_type,
                "ex_date": action.ex_date.isoformat(),
                "announcement_date": (
                    action.announcement_date.isoformat() if action.announcement_date else ""
                ),
                "record_date": action.record_date.isoformat() if action.record_date else "",
                "shares_per_old_share": (
                    str(action.shares_per_old_share)
                    if action.shares_per_old_share is not None else ""
                ),
                "cash_amount": str(action.cash_amount) if action.cash_amount is not None else "",
                "purpose": action.purpose,
                "source": action.source,
                "source_url": action.source_url,
                "retrieved_on": (
                    action.retrieved_on.isoformat() if action.retrieved_on else ""
                ),
            })
