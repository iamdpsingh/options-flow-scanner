"""Read Deribit BTC/ETH inverse option activity for local personal research."""

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, localcontext
from http.client import HTTPException, HTTPSConnection

from .boundary import canonical, decimal_value, no_duplicates

HOST = "www.deribit.com"
ENDPOINT = "/api/v2/public/get_book_summary_by_currency"
LIMIT = 4_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
COINS = ("BTC", "ETH")


def number(value):
    if type(value) not in (int, Decimal):
        raise ValueError("Expected JSON number")
    result = decimal_value(str(value))
    if result < 0:
        raise ValueError("Negative provider amount")
    return result


def nonfinite(_):
    raise ValueError("Nonfinite number in provider response")


def screen(raw, currency, received_at, *, top=20):
    if currency not in COINS or type(top) is not int or not 1 <= top <= 100:
        raise ValueError("Unsupported currency or row count")
    if received_at.tzinfo is None or received_at.utcoffset() or len(raw) > LIMIT:
        raise ValueError("UTC and bounded response required")
    doc = json.loads(
        raw, parse_float=Decimal, parse_constant=nonfinite, object_pairs_hook=no_duplicates
    )
    if not isinstance(doc, dict) or doc.get("jsonrpc") != "2.0" or "error" in doc:
        raise ValueError("Provider error")
    rows = doc.get("result")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
        raise ValueError("Invalid options chain")
    results = []
    seen = set()
    no_ratio = stale = outside = 0
    with localcontext(Context(prec=60)):
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Invalid contract row")
            name = row.get("instrument_name")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Z0-9_.-]{1,100}", name):
                raise ValueError("Invalid contract name")
            if name in seen:
                raise ValueError("Duplicate contract")
            seen.add(name)
            if not re.fullmatch(
                rf"{currency}-[0-9]{{1,2}}[A-Z]{{3}}[0-9]{{2}}-[0-9]+(?:D[0-9]+)?-[CP]", name
            ):
                outside += 1
                continue
            if row.get("base_currency") != currency or row.get("quote_currency") != currency:
                raise ValueError("Incompatible inverse option units")
            stamp = row.get("creation_timestamp")
            if type(stamp) is not int or not 0 < stamp < 8 * 10**12:
                raise ValueError("Invalid provider timestamp")
            source_time = EPOCH + timedelta(milliseconds=stamp)
            if source_time > received_at:
                raise ValueError("Provider timestamp exceeds receipt time")
            if received_at - source_time > timedelta(minutes=15):
                stale += 1
                continue
            volume = number(row["volume"])
            interest = None if row.get("open_interest") is None else number(row["open_interest"])
            if not interest:
                no_ratio += 1
                continue
            results.append(
                {
                    "instrument": name,
                    "summary_at": source_time,
                    "reported_volume_base_coin": volume,
                    "delayed_open_interest_base_coin": interest,
                    "reported_volume_to_delayed_oi": volume / interest,
                }
            )
        results.sort(key=lambda item: (-item["reported_volume_to_delayed_oi"], item["instrument"]))
    return {
        "schema_version": "deribit-option-activity-v1",
        "source": HOST + ENDPOINT,
        "currency": currency,
        "received_at": received_at,
        "response_sha256": hashlib.sha256(raw).hexdigest(),
        "provider_rows": len(rows),
        "eligible_rows": len(results),
        "excluded_missing_or_zero_oi": no_ratio,
        "excluded_stale_summary": stale,
        "excluded_other_series": outside,
        "status": "AVAILABLE" if results else "UNAVAILABLE",
        "activity": results[:top],
        "limitations": [
            "Reported volume includes delayed block RFQ trades. Open interest is reported eight hours late.",
            "Rows can have different summary timestamps. No quote-change time or aggressor direction is inferred.",
            "This profile covers venue inverse options only. It makes no equity chain, expiry skew or execution claims.",
        ],
    }


def capture(currency, top):
    if currency not in COINS or not 1 <= top <= 100:
        raise ValueError("Unsupported request")
    client = HTTPSConnection(HOST, timeout=8)
    try:
        client.request(
            "GET",
            f"{ENDPOINT}?currency={currency}&kind=option",
            headers={"Accept": "application/json"},
        )
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("Provider request unavailable")
        raw = response.read(LIMIT + 1)
        return screen(raw, currency, datetime.now(UTC), top=top)
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--currency", choices=COINS, required=True)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--personal-research", action="store_true", required=True)
    args = parser.parse_args()
    try:
        print(canonical(capture(args.currency, args.top)))
        return 0
    except (
        ValueError,
        OSError,
        TypeError,
        KeyError,
        HTTPException,
        RecursionError,
        ArithmeticError,
    ):
        print(
            "Deribit activity unavailable. Check access, limits, connection and response format.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
