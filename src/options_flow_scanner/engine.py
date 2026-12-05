"""Timestamped chain activity and defined same-expiry 95/105 moneyness skew."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .boundary import Currency, Day, Identifier, Model, Nonnegative, Positive, Timestamp

PROJECT_ID = "MDP-03"


class Contract(Model):
    contract: Identifier
    underlying: Identifier
    expiry: Day
    snapshot_at: Timestamp
    quote_at: Timestamp
    oi_date: Day
    currency: Currency
    side: Literal["put", "call"]
    spot: Positive
    strike: Positive
    bid: Nonnegative
    ask: Positive
    volume: Annotated[int, Field(ge=0, le=10**12)]
    open_interest: Annotated[int | None, Field(ge=0, le=10**12)]
    implied_volatility: Annotated[Nonnegative, Field(le=10)]

    @model_validator(mode="after")
    def clocks(self):
        if (
            self.quote_at > self.snapshot_at
            or self.oi_date > self.snapshot_at.date()
            or self.expiry < self.snapshot_at.date()
        ):
            raise ValueError("Inconsistent chain dates")
        return self


class Options(Model):
    minimum_volume: Annotated[int, Field(ge=0, le=10**12)] = 100
    activity_threshold: Positive = Decimal("2")
    max_quote_age_seconds: Annotated[int, Field(ge=0, le=86400)] = 900
    max_snapshot_age_seconds: Annotated[int, Field(ge=0, le=86400)] = 3600
    max_relative_spread: Positive = Decimal("0.5")
    currency: Currency


def payload_schema():
    return Contract.model_json_schema()


def analyze(records, raw_options, as_of):
    options = Options.model_validate(raw_options)
    contracts, seen, excluded = [], set(), []
    context = None
    for record in records:
        c = Contract.model_validate(record.payload)
        if c.contract in seen:
            raise ValueError("Duplicate chain contract")
        seen.add(c.contract)
        key = (c.underlying, c.expiry, c.snapshot_at, c.spot, c.currency)
        if context is not None and key != context:
            raise ValueError("One underlying, expiry, spot, currency and snapshot required")
        context = key
        if c.currency != options.currency or c.snapshot_at > min(as_of, record.published_at):
            raise ValueError("Ineligible snapshot context")
        age = (as_of - c.quote_at).total_seconds()
        snapshot_age = (as_of - c.snapshot_at).total_seconds()
        reason = None
        if snapshot_age > options.max_snapshot_age_seconds or age > options.max_quote_age_seconds:
            reason = "stale_quote_or_snapshot"
        elif (
            c.bid <= 0
            or c.bid > c.ask
            or (c.ask - c.bid) / ((c.ask + c.bid) / 2) > options.max_relative_spread
        ):
            reason = "unusable_quote"
        if reason:
            excluded.append({"contract": c.contract, "reason": reason})
            continue
        ratio = None if not c.open_interest else Decimal(c.volume) / c.open_interest
        contracts.append((c, record.source_id, ratio))
    ranked = [
        {"contract": c.contract, "volume_to_oi": ratio, "source_id": s, "oi_date": c.oi_date}
        for c, s, ratio in contracts
        if ratio is not None
        and c.volume >= options.minimum_volume
        and ratio > options.activity_threshold
    ]
    ranked.sort(key=lambda r: (-r["volume_to_oi"], r["contract"]))
    selected = {}
    for side, moneyness in [("put", Decimal("0.95")), ("call", Decimal("1.05"))]:
        choices = [(c, s) for c, s, _ in contracts if c.side == side]
        if choices:
            c, s = min(
                choices,
                key=lambda pair: (
                    abs(pair[0].strike - pair[0].spot * moneyness),
                    pair[0].strike,
                    pair[0].contract,
                ),
            )
            selected[side] = {
                "contract": c.contract,
                "strike": c.strike,
                "iv": c.implied_volatility,
                "source_id": s,
            }
    skew = (selected["put"]["iv"] - selected["call"]["iv"]) * 100 if len(selected) == 2 else None
    return {
        "ranked_activity": ranked,
        "selected_skew_contracts": selected,
        "skew_percentage_points": skew,
        "excluded": excluded,
        "zero_or_missing_oi": [c.contract for c, _, r in contracts if r is None],
        "threshold": options.activity_threshold,
    }, [
        "Volume/OI is turnover, not buyer direction or opening-position evidence.",
        "OI may refer to a prior session; field-specific dates are retained.",
    ]
