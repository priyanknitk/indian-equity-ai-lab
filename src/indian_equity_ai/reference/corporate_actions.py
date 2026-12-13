"""Canonical corporate-action events and split/bonus adjustment factors.

Raw OHLCV is never modified. Factors returned here are intended for a derived
price view and are explicitly limited to share-count-changing actions.
"""

import csv
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

ACTION_TYPES = {"split", "bonus", "dividend", "interest", "rights", "buyback", "other"}


@dataclass(frozen=True, slots=True)
class CorporateAction:
    """One normalized corporate action with source provenance."""

    symbol: str
    action_type: str
    ex_date: date
    source: str
    isin: str | None = None
    announcement_date: date | None = None
    record_date: date | None = None
    shares_per_old_share: Decimal | None = None
    cash_amount: Decimal | None = None
    purpose: str = ""
    source_url: str = ""
    retrieved_on: date | None = None
    event_id: str = ""
    series: str | None = None

    def __post_init__(self) -> None:
        symbol = self.symbol.strip().upper()
        series = self.series.strip().upper() if self.series else None
        isin = self.isin.strip().upper() if self.isin else None
        action_type = self.action_type.strip().lower()
        if not symbol and not isin:
            raise ValueError("Corporate action requires a symbol or ISIN")
        if action_type not in ACTION_TYPES:
            raise ValueError(f"Unsupported action_type: {action_type}")
        if not self.source.strip():
            raise ValueError("Corporate action source is required")
        if action_type in {"split", "bonus"} and (
            self.shares_per_old_share is None or self.shares_per_old_share <= 0
        ):
            raise ValueError(
                f"{action_type} requires a positive shares_per_old_share ratio"
            )
        if self.cash_amount is not None and self.cash_amount < 0:
            raise ValueError("cash_amount cannot be negative")
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "series", series)
        object.__setattr__(self, "isin", isin)
        object.__setattr__(self, "action_type", action_type)
        if not self.event_id:
            identity_values = [isin or symbol]
            if series and not isin:
                identity_values.append(series)
            identity_values.extend([
                action_type,
                self.ex_date.isoformat(),
                self.shares_per_old_share or "",
                self.cash_amount or "",
                self.purpose.strip(),
            ])
            identity = "|".join(str(value) for value in identity_values)
            object.__setattr__(self, "event_id", hashlib.sha256(identity.encode()).hexdigest())


def _optional_date(value: str) -> date | None:
    value = value.strip()
    return date.fromisoformat(value) if value else None


def _optional_decimal(value: str) -> Decimal | None:
    value = value.strip()
    if not value:
        return None
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal value: {value}") from exc


def read_corporate_actions_csv(path: Path) -> list[CorporateAction]:
    """Read the project's canonical CSV interchange format."""
    required = {"action_type", "ex_date", "source"}
    actions: list[CorporateAction] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Corporate-actions CSV missing columns: {sorted(missing)}")
        for line_number, row in enumerate(reader, start=2):
            try:
                actions.append(
                    CorporateAction(
                        symbol=row.get("symbol", ""),
                        series=row.get("series") or None,
                        isin=row.get("isin") or None,
                        action_type=row["action_type"],
                        ex_date=date.fromisoformat(row["ex_date"].strip()),
                        announcement_date=_optional_date(row.get("announcement_date", "")),
                        record_date=_optional_date(row.get("record_date", "")),
                        shares_per_old_share=_optional_decimal(
                            row.get("shares_per_old_share", "")
                        ),
                        cash_amount=_optional_decimal(row.get("cash_amount", "")),
                        purpose=row.get("purpose", "").strip(),
                        source=row["source"].strip(),
                        source_url=row.get("source_url", "").strip(),
                        retrieved_on=_optional_date(row.get("retrieved_on", "")),
                    )
                )
            except (KeyError, ValueError) as exc:
                raise ValueError(f"Invalid corporate action at CSV line {line_number}: {exc}") from exc
    return actions


def build_price_adjustment_factors(
    trading_dates: Iterable[date],
    actions: Iterable[CorporateAction],
    as_of_date: date | None = None,
) -> dict[date, Decimal]:
    """Return backward split/bonus factors for each date, on current share basis.

    For a bar before an ex-date, multiply OHLC by the product of 1 /
    shares_per_old_share for subsequent split and bonus events up to the selected
    adjustment date (the latest supplied trading date by default). Dividends,
    rights, buybacks and other actions are deliberately not auto-adjusted.
    """
    dates = sorted(set(trading_dates))
    if not dates:
        return {}
    adjustment_date = as_of_date or dates[-1]
    events = [
        action
        for action in actions
        if action.action_type in {"split", "bonus"}
        and action.ex_date <= adjustment_date
    ]
    result: dict[date, Decimal] = {}
    for trading_date in dates:
        factor = Decimal(1)
        for action in events:
            if trading_date < action.ex_date:
                # __post_init__ guarantees the ratio exists and is positive.
                factor /= action.shares_per_old_share  # type: ignore[operator]
        result[trading_date] = factor
    return result
