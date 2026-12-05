from datetime import UTC, datetime
from decimal import Decimal

import pytest

from av_options_flow_scanner.boundary import digest, execute


def calculate(sample, policy):
    for record in sample["records"]:
        record["payload_sha256"] = digest(record["payload"])
    return execute(sample, policy, "researcher", now=datetime(2026, 12, 5, 12, tzinfo=UTC))["data"]


def test_ratio_and_skew_are_distinct_exact_calculations(sample, policy):
    d = calculate(sample, policy)
    assert Decimal(d["ranked_activity"][0]["volume_to_oi"]) == 3
    assert Decimal(d["skew_percentage_points"]) == 5


@pytest.mark.parametrize("oi", [0, None])
def test_zero_missing_denominator_preserves_unavailable(sample, policy, oi):
    sample["records"][0]["payload"]["open_interest"] = oi
    d = calculate(sample, policy)
    assert len(d["ranked_activity"]) == 1
    assert d["zero_or_missing_oi"] == ["put-synthetic"]


def test_stale_or_wide_quotes_do_not_enter_skew(sample, policy):
    sample["records"][0]["payload"]["quote_at"] = "2026-01-01T00:00:00Z"
    sample["records"][1]["payload"]["ask"] = "20"
    d = calculate(sample, policy)
    assert d["ranked_activity"] == [] and d["skew_percentage_points"] is None
    assert len(d["excluded"]) == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("expiry", "2027-02-15"),
        ("spot", "101"),
        ("currency", "INR"),
        ("snapshot_at", "2026-02-01T12:01:00Z"),
    ],
)
def test_mixed_context_rejected(sample, policy, field, value):
    sample["records"][1]["payload"][field] = value
    with pytest.raises(ValueError):
        calculate(sample, policy)


def test_threshold_is_configurable_and_strict(sample, policy):
    sample["options"]["activity_threshold"] = "3"
    assert calculate(sample, policy)["ranked_activity"] == []
