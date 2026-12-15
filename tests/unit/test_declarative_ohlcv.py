from copy import deepcopy

import pandas as pd
import pytest
from pydantic import ValidationError

from quant_lab.config import StrategyConfig
from quant_lab.strategies.declarative_ohlcv import DeclarativeOHLCV
from quant_lab.strategies.registry import StrategyRegistry


def expression(kind, source, window, shift=0):
    return {
        "operator": kind,
        "input": source,
        "window": window,
        "shift": shift,
        "timeframe": "1h",
        "centered": False,
        "fill": "NONE",
        "closed": True,
    }


@pytest.fixture
def projected_rules():
    return {
        "profile": "ohlcv_design_subset_v1",
        "timeframe": "1h",
        "mode": "LONG_ONLY",
        "warmup_bars": 4,
        "expressions": {
            "previous_open": expression("PRICE", "open", 1, 1),
            "average": expression("SMA", "close", 2),
            "previous_high": expression("ROLLING_MAX", "high", 2, 1),
            "lowest": expression("ROLLING_MIN", "low", 2),
            "range_average": expression("ATR_SMA", "OHLC", 2, 1),
        },
        "long_entry": {"operator": "GT", "left": "close", "right": "previous_high"},
        "long_exit": {"operator": "LE", "left": "close", "right": "average"},
        "short_entry": None,
        "short_exit": None,
    }


@pytest.fixture
def candles():
    return pd.DataFrame(
        {
            "open": [10, 11, 12, 14, 11],
            "high": [12, 13, 16, 15, 13],
            "low": [9, 10, 11, 11, 10],
            "close": [11, 12, 15, 12, 11],
        },
        index=pd.date_range("2026-01-01", periods=5, freq="h", tz="UTC"),
    )


def strategy(parameters):
    config = StrategyConfig(name="declarative_ohlcv", enabled=True, parameters=parameters)
    return StrategyRegistry().discover().create(config)


def test_five_operators_and_exact_long_signals(projected_rules, candles):
    adapter = strategy(projected_rules)
    assert type(adapter) is DeclarativeOHLCV
    expected = {
        "previous_open": [None, 10.0, 11.0, 12.0, 14.0],
        "average": [None, 11.5, 13.5, 13.5, 11.5],
        "previous_high": [None, None, 13.0, 16.0, 16.0],
        "lowest": [None, 9.0, 10.0, 11.0, 10.0],
        "range_average": [None, None, None, 4.0, 4.5],
    }
    features = adapter.prepare_features(candles)
    for name, values in expected.items():
        pd.testing.assert_series_equal(
            features[name], pd.Series(values, index=candles.index, name=name), check_dtype=False
        )
    signals = adapter.generate_signals(candles)
    assert signals.long_entries == (False, False, True, False, False)
    assert signals.long_exits == (False, False, False, True, True)
    assert signals.short_entries == signals.short_exits == (False,) * 5


def test_candidate_configs_have_distinct_causal_signals(projected_rules, candles):
    second_rules = deepcopy(projected_rules)
    second_rules.update(
        mode="SHORT_ONLY",
        long_entry=None,
        long_exit=None,
        short_entry={"operator": "LT", "left": "close", "right": "previous_open"},
        short_exit={"operator": "GE", "left": "close", "right": "average"},
    )
    first, second = strategy(projected_rules), strategy(second_rules)
    a, b = [item.generate_signals(candles) for item in (first, second)]
    assert a != b
    assert b.short_entries == (False, False, False, False, True)
    assert b.short_exits == (False, True, True, False, False)
    changed = candles.copy()
    changed.iloc[-1] *= 3
    for adapter, full in ((first, a), (second, b)):
        prefix = adapter.generate_signals(candles.iloc[:-1])
        perturbed = adapter.generate_signals(changed)
        for field in ("long_entries", "long_exits", "short_entries", "short_exits"):
            assert getattr(prefix, field) == getattr(full, field)[:-1]
            assert getattr(prefix, field) == getattr(perturbed, field)[:-1]


@pytest.mark.parametrize(
    "change",
    [
        {"operator": "EMA"},
        {"shift": -1},
        {"window": "unresolved_param"},
        {"window": 2},
        {"timeframe": "4h"},
        {"input": "OHLC"},
    ],
)
def test_rejects_nonrepresentable_formula(projected_rules, change):
    projected_rules["expressions"]["previous_open"].update(change)
    with pytest.raises(ValidationError):
        strategy(projected_rules)


def test_rejects_unknown_operand_and_runner_timeframe(projected_rules):
    with pytest.raises(ValueError, match="Runner timeframe"):
        DeclarativeOHLCV.required_warmup(projected_rules, "4h")
    projected_rules["long_entry"]["right"] = "unknown"
    with pytest.raises(ValidationError, match="Unknown signal operand"):
        strategy(projected_rules)
