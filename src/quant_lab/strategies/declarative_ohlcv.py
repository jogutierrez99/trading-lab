"""Versioned signal adapter for sealed ohlcv_design_subset_v1 projections."""

import operator
from typing import Annotated, Literal, Self

import pandas as pd
from pydantic import Field, model_validator

from quant_lab.config import StrictModel
from quant_lab.features import atr, sma
from quant_lab.strategies.base import BaseStrategy
from trading_lab_agents.designer_semantics import Expression, Predicate

PRICE_INPUTS = frozenset({"open", "high", "low", "close"})
COMPARISONS = {"GT": operator.gt, "GE": operator.ge, "LT": operator.lt, "LE": operator.le}


class Parameters(StrictModel):
    profile: Literal["ohlcv_design_subset_v1"]
    timeframe: Literal["1h", "4h", "1d"]
    mode: Literal["LONG_ONLY", "SHORT_ONLY"]
    warmup_bars: Annotated[int, Field(strict=True, ge=1, le=100000)]
    expressions: dict[str, Expression] = Field(min_length=1, max_length=20)
    long_entry: Predicate | None
    long_exit: Predicate | None
    short_entry: Predicate | None
    short_exit: Predicate | None

    @model_validator(mode="after")
    def supported(self) -> Self:
        if PRICE_INPUTS.intersection(self.expressions):
            raise ValueError("Formula shadows an OHLC field")
        known = PRICE_INPUTS | self.expressions.keys()
        for expression in self.expressions.values():
            window = expression.window
            if (
                type(window) is not int
                or not 1 <= window <= 10000
                or expression.timeframe != self.timeframe
                or (expression.operator == "ATR_SMA") != (expression.input == "OHLC")
                or (expression.operator == "PRICE" and window != 1)
                or self.warmup_bars < window + expression.shift + (expression.operator == "ATR_SMA")
            ):
                raise ValueError("Unresolved or unsupported formula")
        for rule in (self.long_entry, self.long_exit, self.short_entry, self.short_exit):
            if rule is not None and (rule.left not in known or rule.right not in known):
                raise ValueError("Unknown signal operand")
        enabled, disabled = (
            ((self.long_entry, self.long_exit), (self.short_entry, self.short_exit))
            if self.mode == "LONG_ONLY"
            else ((self.short_entry, self.short_exit), (self.long_entry, self.long_exit))
        )
        if None in enabled or any(rule is not None for rule in disabled):
            raise ValueError("Signal rules contradict the projected mode")
        return self


class DeclarativeOHLCV(BaseStrategy[Parameters]):
    name = "declarative_ohlcv"
    version = "1.0.0"
    description = "Deterministic close-time signals from a fixed OHLCV projection"
    lab_timeframes = ("1h", "4h", "1d")
    lab_modes = ("LONG_ONLY", "SHORT_ONLY")
    parameter_model = Parameters

    @classmethod
    def required_warmup(cls, parameters: dict, timeframe: str) -> int:
        config = Parameters.model_validate(parameters)
        if config.timeframe != timeframe:
            raise ValueError("Runner timeframe contradicts the declarative projection")
        return config.warmup_bars

    def prepare_features(self, candles: pd.DataFrame) -> pd.DataFrame:
        features = candles.loc[:, sorted(PRICE_INPUTS)].copy()
        for name, expression in self.parameters.expressions.items():
            kind, window = expression.operator, expression.window
            if kind == "ATR_SMA":
                values = atr(candles, window)
            else:
                values = candles[expression.input]
                if kind == "SMA":
                    values = sma(values, window)
                elif kind == "ROLLING_MAX":
                    values = values.rolling(window, min_periods=window).max()
                elif kind == "ROLLING_MIN":
                    values = values.rolling(window, min_periods=window).min()
            features[name] = values.shift(expression.shift)
        return features

    @staticmethod
    def _signal(features: pd.DataFrame, predicate: Predicate | None) -> list[bool]:
        if predicate is None:
            return [False] * len(features)
        left, right = features[predicate.left], features[predicate.right]
        result = left.notna() & right.notna() & COMPARISONS[predicate.operator](left, right)
        return result.fillna(False).tolist()

    def generate_long_entries(self, features):
        return self._signal(features, self.parameters.long_entry)

    def generate_long_exits(self, features):
        return self._signal(features, self.parameters.long_exit)

    def generate_short_entries(self, features):
        return self._signal(features, self.parameters.short_entry)

    def generate_short_exits(self, features):
        return self._signal(features, self.parameters.short_exit)
