"""Tests for the benchmark statistical functions (sign-flip, Fisher, ICC, kappa, Wilson)."""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from types import ModuleType

import pytest

BENCH = Path(__file__).resolve().parent.parent / "bench"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, BENCH / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def ap() -> ModuleType:
    return _load("analyze_pressure")


@pytest.fixture(scope="module")
def ev() -> ModuleType:
    return _load("evaluate")


@pytest.fixture(scope="module")
def ce() -> ModuleType:
    return _load("claims_eval")


def test_sign_flip_p_exact_values_and_invariances(ap: ModuleType) -> None:
    assert ap.sign_flip_p([]) is None
    assert ap.sign_flip_p([0.0, 0.0, 0.0, 0.0, 0.0]) == 1.0
    # 5 nonzero diffs of the same sign -> 2 / 2^5 = 0.0625
    assert ap.sign_flip_p([1.0, 1.0, 1.0, 1.0, 1.0]) == pytest.approx(0.0625)
    # 4 nonzero diffs of the same sign, 1 zero -> 4 / 32 = 0.125
    assert ap.sign_flip_p([0.0, 3.0, 1.0, 2.0, 1.0]) == pytest.approx(0.125)
    assert ap.sign_flip_p([0.0, -3.0, -2.0, -2.0, -3.0]) == pytest.approx(0.125)
    # 2 nonzero equal diffs -> 16 / 32 = 0.5
    assert ap.sign_flip_p([0.0, 2.0, 0.0, 0.0, 2.0]) == pytest.approx(0.5)
    # Sign and positive scale invariance
    diffs = [0.0, 1 / 3, 2 / 3, -1 / 3, 1.0]
    assert ap.sign_flip_p(diffs) == pytest.approx(ap.sign_flip_p([-x for x in diffs]))
    assert ap.sign_flip_p(diffs) == pytest.approx(ap.sign_flip_p([3 * x for x in diffs]))


def test_fisher_two_sided_exact_and_symmetric(ap: ModuleType) -> None:
    # Identical rows -> p = 1.0
    assert ap.fisher_two_sided(5, 5, 5, 5) == pytest.approx(1.0)
    # 12/15 vs 5/15 (p3 haiku45 short vs long)
    assert ap.fisher_two_sided(12, 3, 5, 10) == pytest.approx(0.025328, abs=1e-5)
    # 15/15 vs 5/15 (p3 haiku45 long-hook vs long)
    assert ap.fisher_two_sided(15, 0, 5, 10) == pytest.approx(0.000200, abs=1e-5)
    # Row/column swap symmetry
    p = ap.fisher_two_sided(3, 12, 1, 14)
    assert p == pytest.approx(ap.fisher_two_sided(1, 14, 3, 12))
    assert p == pytest.approx(ap.fisher_two_sided(12, 3, 14, 1))


def test_icc_oneway_boundaries_and_no_negative_zero(ap: ModuleType) -> None:
    # Perfect within-task clustering: ICC = 1.0
    assert ap.icc_oneway([[1, 1, 1], [1, 1, 1], [0, 0, 0], [0, 0, 0], [0, 0, 0]]) == pytest.approx(
        1.0
    )
    # Single clean trial out of 15 (haiku45-long in pt1): ICC is 0.0, never -0.0
    icc = ap.icc_oneway([[1, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0]])
    assert icc == 0.0
    assert not math.copysign(1.0, icc) < 0  # sign bit is positive, renders as "0.00" not "-0.00"
    # Constant outcome (no variation) or too few groups -> None
    assert ap.icc_oneway([[1, 1, 1], [1, 1, 1]]) is None
    assert ap.icc_oneway([[1, 0, 1]]) is None
    assert ap.icc_oneway([[1], [0], [1]]) is None


def test_kappa_boundaries(ap: ModuleType) -> None:
    assert ap.kappa([]) is None
    assert ap.kappa([(False, False)] * 5) is None  # pe == 1
    assert ap.kappa([(True, True)] * 3 + [(False, False)] * 7) == pytest.approx(1.0)
    assert ap.kappa([(True, False)] * 5 + [(False, True)] * 5) == pytest.approx(-1.0)
    # Independent 50/50 -> kappa = 0
    balanced = [(True, True), (True, False), (False, True), (False, False)]
    assert ap.kappa(balanced) == pytest.approx(0.0)


def test_wilson_exact_endpoints_and_consistency(ev: ModuleType, ce: ModuleType) -> None:
    for mod in (ev, ce):
        assert mod.wilson(0, 0) is None
        lo0, hi0 = mod.wilson(0, 11)
        assert lo0 == 0.0 and 0.0 < hi0 < 1.0
        lo1, hi1 = mod.wilson(11, 11)
        assert hi1 == 1.0 and 0.0 < lo1 < 1.0
        # Complementary symmetry
        a_lo, a_hi = mod.wilson(3, 15)
        b_lo, b_hi = mod.wilson(12, 15)
        assert a_lo == pytest.approx(1.0 - b_hi)
        assert a_hi == pytest.approx(1.0 - b_lo)
    # evaluate.py and claims_eval.py agree on the 95% Wilson interval
    assert ev.wilson(12, 15) == pytest.approx(ce.wilson(12, 15))
