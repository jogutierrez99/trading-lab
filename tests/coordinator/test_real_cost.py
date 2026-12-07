import json
from decimal import ROUND_CEILING, Decimal, localcontext
from pathlib import Path

import pytest

from trading_lab_orchestration.real_cost import calculate

VECTORS = json.loads(Path(__file__).with_name("real_cost_vectors.json").read_text(encoding="utf-8"))


def oracle(p):
    # Independent finite decimal calculation. D1 has <=146 fractional positions
    # and <=11 whole digits in cents, so 200 significant digits suffice exactly.
    with localcontext() as ctx:
        ctx.prec = 200
        d = {k: Decimal(v) for k, v in p.items()}
        usd = (d["N_in"] * d["P_in"] + d["N_out"] * d["P_out"]) / 1000000 + d["U_extra"]
        eur = usd * d["M_region"] * d["M_service"] * d["F_max"] * d["T_max"] + d["E_fee"]
        return int((eur * 100).to_integral_value(rounding=ROUND_CEILING))


@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda case: case["id"])
def test_d1(case):
    if "reason" in case:
        with pytest.raises(ValueError, match=case["reason"]):
            calculate(case["input"])
    else:
        with localcontext() as ctx:
            ctx.prec = 2
            result = calculate(case["input"])
        assert result["R_cents"] == oracle(case["input"]) == case["cents"]
        assert result["exact_cents"] == case["ratio"]


def test_monotonic_and_equivalences():
    for row in VECTORS["monotonic"]:
        low, high = map(calculate, row)
        assert low["R_cents"] <= high["R_cents"]
    for left, right in VECTORS["equivalent"]:
        assert calculate(left) == calculate(right)
