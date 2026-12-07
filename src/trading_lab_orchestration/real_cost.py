"""Exact D1 calculation. Values have no authority over a ledger or transport."""

import re
from fractions import Fraction
from hashlib import sha256

from .contracts import canonical

RANGES = {
    "P_in": (0, 100000),
    "P_out": (0, 100000),
    "U_extra": (0, 100),
    "M_region": (1, 10),
    "M_service": (1, 10),
    "F_max": (0, 10),
    "T_max": (1, 3),
    "E_fee": (0, 100),
}
TOKEN_LIMITS = {"N_in": 2000000, "N_out": 128000}
DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,28})?")


def _bounded_ratio(numerator, denominator):
    if max(numerator.bit_length(), denominator.bit_length()) > 2048:
        raise ValueError("RATIONAL_SIZE_LIMIT")
    value = Fraction(numerator, denominator)
    if max(value.numerator.bit_length(), value.denominator.bit_length()) > 1024:
        raise ValueError("RATIONAL_SIZE_LIMIT")
    return value


def _multiply(left, right):
    return _bounded_ratio(left.numerator * right.numerator, left.denominator * right.denominator)


def _add(left, right):
    # Reduced operands have at most 1024 bits, so each cross-product fits 2048.
    numerator = left.numerator * right.denominator + right.numerator * left.denominator
    return _bounded_ratio(numerator, left.denominator * right.denominator)


def calculate(inputs):
    if type(inputs) is not dict or set(inputs) != RANGES.keys() | TOKEN_LIMITS.keys():
        raise ValueError("CLOSED_MATH_FIELDS_REQUIRED")
    values = {}
    normalized = dict(inputs)
    for name, maximum in TOKEN_LIMITS.items():
        value = inputs[name]
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError("TOKEN_INTEGER_OR_RANGE")
        values[name] = value
    for name, (low, high) in RANGES.items():
        value = inputs[name]
        if type(value) is not str:
            raise ValueError("DECIMAL_STRING_REQUIRED")
        if len(value) > 35:
            raise ValueError("DECIMAL_LENGTH_LIMIT")
        if not DECIMAL.fullmatch(value):
            raise ValueError("DECIMAL_SYNTAX_OR_SCALE")
        number = Fraction(value)
        if not low <= number <= high or (name == "F_max" and not number):
            raise ValueError("ECONOMIC_INTERVAL")
        values[name] = number
        if "." in value:
            normalized[name] = value.rstrip("0").rstrip(".")
    # D1 denominators divide 10**146 throughout. Even unreduced cross-products
    # occupy < 2048 bits. Fixed arity and lexical bounds apply before conversion.
    token_rates = _add(
        _multiply(values["N_in"], values["P_in"]), _multiply(values["N_out"], values["P_out"])
    )
    tokens = _multiply(token_rates, Fraction(1, 1000000))
    subtotal = _add(tokens, values["U_extra"])
    usd = _multiply(_multiply(subtotal, values["M_region"]), values["M_service"])
    eur = _add(_multiply(_multiply(usd, values["F_max"]), values["T_max"]), values["E_fee"])
    cents = _multiply(100, eur)
    ratios = {}
    for key, value in (
        ("token_usd", tokens),
        ("U_max_USD", usd),
        ("E_max_EUR", eur),
        ("exact_cents", cents),
    ):
        ratios[key] = {"numerator": str(value.numerator), "denominator": str(value.denominator)}
    return {
        **ratios,
        "R_cents": (cents.numerator + cents.denominator - 1) // cents.denominator,
        "math_inputs_sha256": sha256(canonical(normalized).encode()).hexdigest(),
    }
