"""Date-stamped security identity, status, and symbol-transition models."""

import csv
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SecurityIdentity:
    """A stable exchange security identity; an ISIN is required when known."""

    isin: str
    name: str = ""
    source: str = ""
    source_url: str = ""

    def __post_init__(self) -> None:
        isin = self.isin.strip().upper()
        if not isin:
            raise ValueError("Security identity requires a non-empty ISIN")
        object.__setattr__(self, "isin", isin)
        object.__setattr__(self, "name", self.name.strip())


@dataclass(frozen=True, slots=True)
class IdentityObservation:
    """Evidence that an exchange identifier tuple existed on one date."""

    observation_date: date
    exchange: str
    segment: str
    symbol: str
    series: str
    isin: str | None
    exchange_instrument_id: str | None
    source: str
    source_url: str = ""
    retrieved_at: datetime | None = None

    def __post_init__(self) -> None:
        exchange = self.exchange.strip().upper()
        segment = self.segment.strip().upper()
        symbol = self.symbol.strip().upper()
        series = self.series.strip().upper()
        isin = self.isin.strip().upper() if self.isin else None
        instrument_id = (
            self.exchange_instrument_id.strip()
            if self.exchange_instrument_id
            else None
        )
        if not exchange or not segment or not symbol or not series:
            raise ValueError("Identity observation requires exchange, segment, symbol and series")
        if not self.source.strip():
            raise ValueError("Identity observation requires a source")
        object.__setattr__(self, "exchange", exchange)
        object.__setattr__(self, "segment", segment)
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "series", series)
        object.__setattr__(self, "isin", isin)
        object.__setattr__(self, "exchange_instrument_id", instrument_id)

    @property
    def observation_id(self) -> str:
        values = (
            self.observation_date.isoformat(), self.exchange, self.segment,
            self.symbol, self.series, self.isin or "", self.exchange_instrument_id or "",
            self.source,
        )
        return hashlib.sha256("|".join(values).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class SecurityStatusObservation:
    """Point-in-time trading status from an exchange security master."""

    observation_date: date
    exchange: str
    segment: str
    symbol: str
    series: str
    isin: str | None
    exchange_instrument_id: str | None
    instrument_name: str
    listing_date: date | None
    removal_date: date | None
    readmission_date: date | None
    normal_market_status: str
    normal_market_eligibility: str
    deletion_flag: str
    security_type: str
    source: str
    source_url: str = ""
    retrieved_at: datetime | None = None

    def __post_init__(self) -> None:
        observation = IdentityObservation(
            self.observation_date, self.exchange, self.segment, self.symbol,
            self.series, self.isin, self.exchange_instrument_id, self.source,
            self.source_url, self.retrieved_at,
        )
        object.__setattr__(self, "exchange", observation.exchange)
        object.__setattr__(self, "segment", observation.segment)
        object.__setattr__(self, "symbol", observation.symbol)
        object.__setattr__(self, "series", observation.series)
        object.__setattr__(self, "isin", observation.isin)
        object.__setattr__(
            self, "exchange_instrument_id", observation.exchange_instrument_id
        )


@dataclass(frozen=True, slots=True)
class SymbolTransition:
    """An explicit exchange-published symbol change effective on a date."""

    effective_date: date
    exchange: str
    segment: str
    old_symbol: str
    new_symbol: str
    source: str
    source_url: str = ""
    retrieved_at: datetime | None = None

    def __post_init__(self) -> None:
        old_symbol = self.old_symbol.strip().upper()
        new_symbol = self.new_symbol.strip().upper()
        if not old_symbol or not new_symbol or old_symbol == new_symbol:
            raise ValueError("Symbol transition requires distinct old and new symbols")
        if not self.source.strip():
            raise ValueError("Symbol transition requires a source")
        object.__setattr__(self, "exchange", self.exchange.strip().upper())
        object.__setattr__(self, "segment", self.segment.strip().upper())
        object.__setattr__(self, "old_symbol", old_symbol)
        object.__setattr__(self, "new_symbol", new_symbol)


@dataclass(frozen=True, slots=True)
class IdentityResolution:
    """An exact-date identity result; None means no observed ISIN."""

    observation_date: date
    requested_symbol: str
    resolved_symbol: str
    series: str
    isin: str | None
    observations: tuple[IdentityObservation, ...]

    @property
    def security_identity(self) -> SecurityIdentity | None:
        """Return a stable identity only when exact evidence supplies an ISIN."""
        if not self.isin:
            return None
        source_urls = {item.source_url for item in self.observations if item.source_url}
        return SecurityIdentity(
            isin=self.isin,
            name="",
            source=", ".join(sorted(
                {item.source for item in self.observations}
            )),
            source_url=next(iter(source_urls)) if len(source_urls) == 1 else "",
        )


class IdentityResolutionError(ValueError):
    """Raised when explicit source evidence does not resolve uniquely."""


def resolve_symbol_at_date(
    symbol: str,
    observation_date: date,
    transitions: Iterable[SymbolTransition],
    exchange: str = "NSE",
    segment: str = "CM",
) -> str:
    """Follow explicit transitions at a date without inferring validity intervals."""
    current = symbol.strip().upper()
    candidates = sorted(
        (
            item for item in transitions
            if item.exchange == exchange.upper() and item.segment == segment.upper()
        ),
        key=lambda item: item.effective_date,
    )
    for _ in range(len(candidates) + 1):
        forward = [
            item for item in candidates
            if item.old_symbol == current and item.effective_date <= observation_date
        ]
        backward = [
            item for item in candidates
            if item.new_symbol == current and item.effective_date > observation_date
        ]
        next_symbols: set[str] = set()
        if forward:
            latest_date = max(item.effective_date for item in forward)
            next_symbols.update(
                item.new_symbol for item in forward if item.effective_date == latest_date
            )
        if backward:
            earliest_date = min(item.effective_date for item in backward)
            next_symbols.update(
                item.old_symbol for item in backward if item.effective_date == earliest_date
            )
        if not next_symbols:
            return current
        if len(next_symbols) != 1:
            raise IdentityResolutionError(
                f"Ambiguous symbol transition for {current} on {observation_date}"
            )
        next_symbol = next(iter(next_symbols))
        if next_symbol == current:
            return current
        current = next_symbol
    raise IdentityResolutionError(f"Cyclic symbol transitions for {symbol}")


def resolve_identity(
    symbol: str,
    series: str,
    observation_date: date,
    observations: Iterable[IdentityObservation],
    transitions: Iterable[SymbolTransition] = (),
    exchange: str = "NSE",
    segment: str = "CM",
) -> IdentityResolution:
    """Resolve only exact-date evidence, applying explicit symbol transitions."""
    transition_list = list(transitions)
    resolved_symbol = resolve_symbol_at_date(
        symbol, observation_date, transition_list, exchange, segment
    )
    matches = tuple(
        item for item in observations
        if item.observation_date == observation_date
        and item.exchange == exchange.upper()
        and item.segment == segment.upper()
        and item.symbol == resolved_symbol
        and item.series == series.strip().upper()
    )
    isins = {item.isin for item in matches if item.isin}
    if len(isins) > 1:
        raise IdentityResolutionError(
            f"Conflicting ISIN observations for {resolved_symbol}/{series} "
            f"on {observation_date}: {sorted(isins)}"
        )
    return IdentityResolution(
        observation_date=observation_date,
        requested_symbol=symbol.strip().upper(),
        resolved_symbol=resolved_symbol,
        series=series.strip().upper(),
        isin=next(iter(isins), None),
        observations=matches,
    )


_IDENTITY_FIELDS = [
    "observation_date", "exchange", "segment", "symbol", "series", "isin",
    "exchange_instrument_id", "source", "source_url", "retrieved_at",
]

_STATUS_FIELDS = _IDENTITY_FIELDS[:7] + [
    "instrument_name", "listing_date", "removal_date", "readmission_date",
    "normal_market_status", "normal_market_eligibility", "deletion_flag",
    "security_type",
] + _IDENTITY_FIELDS[7:]

_TRANSITION_FIELDS = [
    "effective_date", "exchange", "segment", "old_symbol", "new_symbol",
    "source", "source_url", "retrieved_at",
]


def _date_value(value: date | None) -> str:
    return value.isoformat() if value else ""


def _datetime_value(value: datetime | None) -> str:
    return value.isoformat() if value else ""


def write_identity_observations_csv(
    observations: Iterable[IdentityObservation], path: Path
) -> None:
    """Write canonical exact-date identity observations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_IDENTITY_FIELDS)
        writer.writeheader()
        for item in observations:
            writer.writerow({
                "observation_date": _date_value(item.observation_date),
                "exchange": item.exchange,
                "segment": item.segment,
                "symbol": item.symbol,
                "series": item.series,
                "isin": item.isin or "",
                "exchange_instrument_id": item.exchange_instrument_id or "",
                "source": item.source,
                "source_url": item.source_url,
                "retrieved_at": _datetime_value(item.retrieved_at),
            })


def write_security_status_observations_csv(
    observations: Iterable[SecurityStatusObservation], path: Path
) -> None:
    """Write canonical MII security-status observations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_STATUS_FIELDS)
        writer.writeheader()
        for item in observations:
            writer.writerow({
                "observation_date": _date_value(item.observation_date),
                "exchange": item.exchange,
                "segment": item.segment,
                "symbol": item.symbol,
                "series": item.series,
                "isin": item.isin or "",
                "exchange_instrument_id": item.exchange_instrument_id or "",
                "instrument_name": item.instrument_name,
                "listing_date": _date_value(item.listing_date),
                "removal_date": _date_value(item.removal_date),
                "readmission_date": _date_value(item.readmission_date),
                "normal_market_status": item.normal_market_status,
                "normal_market_eligibility": item.normal_market_eligibility,
                "deletion_flag": item.deletion_flag,
                "security_type": item.security_type,
                "source": item.source,
                "source_url": item.source_url,
                "retrieved_at": _datetime_value(item.retrieved_at),
            })


def write_symbol_transitions_csv(
    transitions: Iterable[SymbolTransition], path: Path
) -> None:
    """Write canonical dated symbol transitions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_TRANSITION_FIELDS)
        writer.writeheader()
        for item in transitions:
            writer.writerow({
                "effective_date": _date_value(item.effective_date),
                "exchange": item.exchange,
                "segment": item.segment,
                "old_symbol": item.old_symbol,
                "new_symbol": item.new_symbol,
                "source": item.source,
                "source_url": item.source_url,
                "retrieved_at": _datetime_value(item.retrieved_at),
            })


def read_identity_observations_csv(path: Path) -> list[IdentityObservation]:
    """Read canonical identity observations."""
    observations: list[IdentityObservation] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = set(_IDENTITY_FIELDS) - {"source_url", "retrieved_at"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Identity-observation CSV missing columns: {sorted(missing)}")
        for line_number, row in enumerate(reader, start=2):
            try:
                observations.append(IdentityObservation(
                    observation_date=date.fromisoformat(row["observation_date"]),
                    exchange=row["exchange"],
                    segment=row["segment"],
                    symbol=row["symbol"],
                    series=row["series"],
                    isin=row.get("isin") or None,
                    exchange_instrument_id=row.get("exchange_instrument_id") or None,
                    source=row["source"],
                    source_url=row.get("source_url", ""),
                    retrieved_at=(
                        datetime.fromisoformat(row["retrieved_at"])
                        if row.get("retrieved_at") else None
                    ),
                ))
            except ValueError as exc:
                raise ValueError(
                    f"Invalid identity observation at line {line_number}: {exc}"
                ) from exc
    return observations


def read_symbol_transitions_csv(path: Path) -> list[SymbolTransition]:
    """Read canonical explicit symbol transitions."""
    transitions: list[SymbolTransition] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = set(_TRANSITION_FIELDS) - {"source_url", "retrieved_at"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Symbol-transition CSV missing columns: {sorted(missing)}")
        for line_number, row in enumerate(reader, start=2):
            try:
                transitions.append(SymbolTransition(
                    effective_date=date.fromisoformat(row["effective_date"]),
                    exchange=row["exchange"],
                    segment=row["segment"],
                    old_symbol=row["old_symbol"],
                    new_symbol=row["new_symbol"],
                    source=row["source"],
                    source_url=row.get("source_url", ""),
                    retrieved_at=(
                        datetime.fromisoformat(row["retrieved_at"])
                        if row.get("retrieved_at") else None
                    ),
                ))
            except ValueError as exc:
                raise ValueError(
                    f"Invalid symbol transition at line {line_number}: {exc}"
                ) from exc
    return transitions


def read_security_status_observations_csv(
    path: Path,
) -> list[SecurityStatusObservation]:
    """Read canonical MII security-status observations."""
    statuses: list[SecurityStatusObservation] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = set(_STATUS_FIELDS) - {
            "listing_date", "removal_date", "readmission_date",
            "source_url", "retrieved_at",
        }
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Security-status CSV missing columns: {sorted(missing)}")
        for line_number, row in enumerate(reader, start=2):
            try:
                statuses.append(SecurityStatusObservation(
                    observation_date=date.fromisoformat(row["observation_date"]),
                    exchange=row["exchange"],
                    segment=row["segment"],
                    symbol=row["symbol"],
                    series=row["series"],
                    isin=row.get("isin") or None,
                    exchange_instrument_id=row.get("exchange_instrument_id") or None,
                    instrument_name=row["instrument_name"],
                    listing_date=(
                        date.fromisoformat(row["listing_date"])
                        if row.get("listing_date") else None
                    ),
                    removal_date=(
                        date.fromisoformat(row["removal_date"])
                        if row.get("removal_date") else None
                    ),
                    readmission_date=(
                        date.fromisoformat(row["readmission_date"])
                        if row.get("readmission_date") else None
                    ),
                    normal_market_status=row["normal_market_status"],
                    normal_market_eligibility=row["normal_market_eligibility"],
                    deletion_flag=row["deletion_flag"],
                    security_type=row["security_type"],
                    source=row["source"],
                    source_url=row.get("source_url", ""),
                    retrieved_at=(
                        datetime.fromisoformat(row["retrieved_at"])
                        if row.get("retrieved_at") else None
                    ),
                ))
            except ValueError as exc:
                raise ValueError(
                    f"Invalid security status at line {line_number}: {exc}"
                ) from exc
    return statuses
