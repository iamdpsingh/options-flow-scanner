import json
import sys
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from options_flow_scanner import deribit

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def row(name, volume=0.75, oi=0.25):
    return {
        "instrument_name": name,
        "volume": volume,
        "open_interest": oi,
        "base_currency": "BTC",
        "quote_currency": "BTC",
        "creation_timestamp": int(NOW.timestamp() * 1000) - 1000,
    }


def encode(rows):
    return json.dumps({"jsonrpc": "2.0", "result": rows}).encode()


def test_fractional_amounts_and_explicit_delayed_oi():
    old = row("BTC-3JAN26-80000-C")
    old["creation_timestamp"] -= 16 * 60 * 1000
    raw = encode(
        [
            row("BTC-3JAN26-90000-P"),
            row("BTC-3JAN26-95000-C", 0.5, 1.0),
            row("BTC-3JAN26-100000-C", 1, None),
            row("BTC-3JAN26-97000-C", 1, 0),
            old,
        ]
    )
    out = deribit.screen(raw, "BTC", NOW, top=1)
    assert out["eligible_rows"] == 2
    assert out["excluded_missing_or_zero_oi"] == 2
    assert out["excluded_stale_summary"] == 1
    assert len(out["activity"]) == 1
    assert out["activity"][0]["reported_volume_to_delayed_oi"] == 3


@pytest.mark.parametrize(
    "kind", ["wrong_units", "duplicate", "future", "nan", "negative", "api_error"]
)
def test_invalid_response_rejected(kind):
    r = row("BTC-3JAN26-90000-P")
    if kind == "wrong_units":
        r["quote_currency"] = "USD"
    elif kind == "future":
        r["creation_timestamp"] += 2000
    elif kind == "nan":
        r["volume"] = float("nan")
    elif kind == "negative":
        r["volume"] = -1
    body = encode([r, r] if kind == "duplicate" else [r])
    if kind == "api_error":
        body = b'{"jsonrpc":"2.0","error":{"code":123}}'
    with pytest.raises(ValueError):
        deribit.screen(body, "BTC", NOW)


def test_cli_validates_one_public_request_and_handles_http_failure(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["deribit", "--currency", "BTC", "--personal-research"])
    with patch.object(deribit, "HTTPSConnection") as factory:
        client = factory.return_value
        reply = client.getresponse.return_value
        reply.status = 200
        reply.read.return_value = encode([row("BTC-3JAN26-90000-P", 1, None)])
        assert deribit.main() == 0
        assert json.loads(capsys.readouterr().out)["status"] == "UNAVAILABLE"
        client.request.assert_called_once_with(
            "GET",
            deribit.ENDPOINT + "?currency=BTC&kind=option",
            headers={"Accept": "application/json"},
        )
        reply.status = 429
        assert deribit.main() == 2
        assert "unavailable" in capsys.readouterr().err
        assert reply.read.call_count == 1
        assert client.close.call_count == 2
