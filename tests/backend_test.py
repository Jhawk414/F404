"""Tests for the ADR-0016 SolverBackend contract and optional Rust backend."""

import builtins
from pathlib import Path
import sys
import types

import pytest

from f404 import (
    DesignInputs,
    InfeasibleDesignError,
    OffTableError,
    design,
    run_point,
    sweep,
)
from f404.backend import RustBackend, get_backend
from f404.cycle_spec import CycleSpec
from f404.deck import Deck
from f404.problems import MaxTt7TooLowError
from f404.verify import compare, load_reference, measure

REPO_ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = REPO_ROOT / "benchmarks" / ".cache"


def _has_rust_and_data() -> bool:
    try:
        import cycle_solver  # noqa: F401
    except ImportError:
        return False
    return (
        (CACHE_DIR / "air_jeta_full.gtgas").is_file()
        and (CACHE_DIR / "atm_us1976.json").is_file()
        and (CACHE_DIR / "f404_maps.json").is_file()
    )


def test_invalid_solver_and_pycycle_arg_rejection(monkeypatch):
    with pytest.raises(ValueError, match="solver must be one of"):
        get_backend("unknown")
    with pytest.raises(ValueError, match="cannot be passed"):
        get_backend("pycycle", data_dir="/tmp")
    with pytest.raises(ValueError, match="cannot be passed"):
        get_backend("pycycle", gas_table="/tmp/x.gtgas")
    # Exported env vars must be ignored when solver='pycycle'.
    monkeypatch.setenv("F404_DATA_DIR", "/nonexistent")
    monkeypatch.setenv("F404_GAS_TABLE", "/nonexistent/x.gtgas")
    assert get_backend("pycycle").name == "pycycle"


def test_missing_wheel_error_message_never_suggests_pip_install(monkeypatch):
    real_import = builtins.__import__

    def _fake_import(name, *args, **kwargs):
        if name == "cycle_solver":
            raise ImportError("no module named cycle_solver")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "cycle_solver", raising=False)
    monkeypatch.setattr(builtins, "__import__", _fake_import)
    with pytest.raises(ImportError) as excinfo:
        get_backend("rust")
    msg = str(excinfo.value)
    assert "solver_ci.yml" in msg
    assert "maturin" in msg
    assert "pip install cycle-solver" not in msg


def test_incompatible_wheel_version_rejected(monkeypatch):
    fake = types.ModuleType("cycle_solver")
    fake.__version__ = "0.2.0"
    monkeypatch.setitem(sys.modules, "cycle_solver", fake)
    with pytest.raises(RuntimeError, match=">=0.3.0,<0.4.0"):
        get_backend("rust")


def test_missing_data_dir_error_mentions_checkout(monkeypatch):
    if not _has_rust_and_data():
        fake = types.ModuleType("cycle_solver")
        fake.__version__ = "0.3.0"
        monkeypatch.setitem(sys.modules, "cycle_solver", fake)
    monkeypatch.delenv("F404_DATA_DIR", raising=False)
    monkeypatch.delenv("F404_GAS_TABLE", raising=False)
    with pytest.raises(FileNotFoundError, match="repository checkout"):
        RustBackend()


@pytest.mark.skipif(not _has_rust_and_data(), reason="requires cycle_solver 0.3.0 wheel and exported F404 data")
def test_rust_backend_design_verify_sweep_and_errors(tmp_path):
    eng = design(solver="rust", data_dir=CACHE_DIR)
    with pytest.raises(AttributeError, match="does not expose an OpenMDAO Problem"):
        _ = eng.prob

    # verify.measure() works identically on RustBackend.
    measured = measure(solver="rust", data_dir=CACHE_DIR)
    ref = load_reference()
    checks = compare(measured, ref)
    assert all(c["ok"] for c in checks), [c for c in checks if not c["ok"]]

    # Single-point order independence.
    p1 = run_point(eng, mode="dry", alt=5000.0, mach=0.8, dts=0.0, throttle=3100.0)
    _ = run_point(eng, mode="wet", alt=15000.0, mach=0.6, dts=20.0, throttle=3500.0)
    p2 = run_point(eng, mode="dry", alt=5000.0, mach=0.8, dts=0.0, throttle=3100.0)
    assert p1["converged"] and p2["converged"]
    assert p1["Fn"] == p2["Fn"]
    assert p1["off_table"] in ("none",) or isinstance(p1["off_table"], str)

    # Lossless CSV round-trip of off_table column.
    deck = sweep(
        eng, mode="dry", mach=[0.0, 0.8], alt=[0.0, 5000.0], dts=[0.0], throttle=[3100.0],
        out_dir=tmp_path,
    )
    assert "off_table" in deck
    reloaded = Deck.read_csv(tmp_path / "cycle_deck_dry.csv")
    assert list(reloaded["off_table"]) == list(deck["off_table"])

    # Custom CycleSpec without a Rust builder raises NotImplementedError.
    from f404.problems import F404CycleSpec

    class _CustomSpec(F404CycleSpec):
        name = "custom_dummy"

    with pytest.raises(NotImplementedError, match="custom_dummy"):
        design(cycle=_CustomSpec(), solver="rust", data_dir=CACHE_DIR)

    # max_Tt7 below Tt6 raises MaxTt7TooLowError.
    with pytest.raises(MaxTt7TooLowError):
        design(DesignInputs(max_Tt7=1200.0), solver="rust", data_dir=CACHE_DIR)

    # Verify OffTableError is a subclass of InfeasibleDesignError.
    assert issubclass(OffTableError, InfeasibleDesignError)

    # Engine is hashable by identity on RustBackend (eq=False).
    assert isinstance(hash(eng), int)

    # SMW stall margins are populated and finite.
    import math
    assert math.isfinite(p1["fan_SMW"])
    assert math.isfinite(p1["hpc_SMW"])

    # diagnostics=True emits the standard diagnostic columns.
    diag_deck = sweep(
        eng, mode="dry", mach=[0.8], alt=[5000.0], dts=[0.0], throttle=[3100.0],
        diagnostics=True,
    )
    for col in ("newton_iters", "final_residual", "bound_clipped", "bridge_failed"):
        assert col in diag_deck

    # W saturation inside 1% margin raises InfeasibleDesignError (matches pyCycle).
    with pytest.raises(InfeasibleDesignError):
        design(DesignInputs(fan_PR=2.65), solver="rust", data_dir=CACHE_DIR)

    # Pinned balance bound raises InfeasibleDesignError with canonical saturated name.
    with pytest.raises(InfeasibleDesignError) as excinfo:
        design(DesignInputs(mil_Tt4=2000.0), solver="rust", data_dir=CACHE_DIR)
    assert excinfo.value.code == "at_bound"
    assert excinfo.value.saturated

    with pytest.raises(InfeasibleDesignError) as excinfo_w:
        design(DesignInputs(fan_PR=2.4, hpc_PR=4.0), solver="rust", data_dir=CACHE_DIR)
    assert excinfo_w.value.saturated == ("balance.W",)

    from f404.problems import F404CycleSpec

    # Verify all five DESIGN balances report canonical names when pinned.
    orig_bounds = F404CycleSpec.design_bounds
    try:
        for bal_name, tight_bounds in (
            ("W", {"W": (140.0, 143.0)}),
            ("BPR", {"BPR": (0.76, 0.85)}),
            ("FAR_core", {"FAR_core": (0.028, 0.05)}),
            ("hpt_PR", {"hpt_PR": (2.7, 3.5)}),
            ("lpt_PR", {"lpt_PR": (2.5, 3.5)}),
        ):
            def _custom_bounds(self, inputs, _tb=tight_bounds, _ob=orig_bounds):
                b = dict(_ob(self, inputs))
                b.update(_tb)
                return b

            F404CycleSpec.design_bounds = _custom_bounds
            with pytest.raises(InfeasibleDesignError) as excinfo_b:
                design(DesignInputs(), solver="rust", data_dir=CACHE_DIR)
            assert excinfo_b.value.saturated == (f"balance.{bal_name}",), (
                f"expected ('balance.{bal_name}',), got {excinfo_b.value.saturated}"
            )
    finally:
        F404CycleSpec.design_bounds = orig_bounds

    # Wet T7 below Tt6 reports 'target' (matching pyCycle).
    row_low_t7 = run_point(eng, mode="wet", alt=0.0, mach=0.001, dts=0.0, throttle=1200.0)
    assert not row_low_t7["converged"]
    assert row_low_t7["failure"] == "target"
