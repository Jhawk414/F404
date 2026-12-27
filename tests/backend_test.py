"""Tests for the ADR-0016 SolverBackend contract and the Rust backend."""

import sys

from conftest import needs_rust
import pytest

import f404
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
    pytest.importorskip("pycycle")
    assert get_backend("pycycle").name == "pycycle"


def test_missing_extension_error_says_how_to_build_it(monkeypatch):
    monkeypatch.delattr(f404, "_solver", raising=False)
    monkeypatch.setitem(sys.modules, "f404._solver", None)
    # The default solver, and an error even where pyCycle is installed and could run instead.
    with pytest.raises(ImportError, match="uv sync --extra all") as excinfo:
        design()
    assert "solver='pycycle'" in str(excinfo.value) and "f404[pycycle]" in str(excinfo.value)
    assert "pip install cycle-solver" not in str(excinfo.value)


@needs_rust
def test_packaged_tables_match_the_override_files(monkeypatch, rust_tables, tmp_path):
    for name in ("F404_DATA_DIR", "F404_GAS_TABLE"):
        monkeypatch.delenv(name, raising=False)
    gtgas = rust_tables / "air_jeta_f404.gtgas"
    packaged = RustBackend()
    assert (packaged.data_dir, packaged.gas_table) == (None, None)
    for backend in (RustBackend(data_dir=rust_tables), RustBackend(gas_table=gtgas)):
        assert backend.versions() == packaged.versions()
        assert backend.gas_table_sha256 == packaged.gas_table_sha256

    # An empty argument is a mistake, but an empty variable counts as unset.
    for name in ("data_dir", "gas_table"):
        with pytest.raises(ValueError, match=f"{name} must be a non-empty path"):
            RustBackend(**{name: ""})
        monkeypatch.setenv(f"F404_{name.upper()}", "")
    assert RustBackend().versions() == packaged.versions()

    # An override that is missing files is an error, never a fall back to the packaged tables.
    with pytest.raises(FileNotFoundError, match="atm_us1976.json"):
        RustBackend(data_dir=tmp_path, gas_table=gtgas)
    monkeypatch.setenv("F404_GAS_TABLE", str(tmp_path / "gone.gtgas"))
    with pytest.raises(FileNotFoundError, match="gone.gtgas"):
        RustBackend()


@needs_rust
def test_pycycle_only_features_name_the_solver_and_the_extra():
    from f404 import studio
    from f404.problems import F404CycleSpec

    class _CustomSpec(F404CycleSpec):
        name = "custom_dummy"

    eng = design()
    assert eng.backend.name == "rust"
    path, custom = "DESIGN.burner.dPqP", _CustomSpec()
    for error, call in (
        (AttributeError, lambda: eng.prob),
        (NotImplementedError, lambda: design(cycle=custom)),
        (NotImplementedError, lambda: studio.DesignStudy(cycle=custom).run()),
        (ValueError, lambda: studio.DesignStudy(cases=[{path: 0.08}])),
        (ValueError, lambda: studio.jacobian(eng, [path], ["Fn"])),
        (ValueError, lambda: studio.jacobian(eng, ["hpc_PR"], [path])),
        (TypeError, lambda: studio.DesignStudy(derived={"x": lambda prob, pt: 1.0})),
    ):
        with pytest.raises(error) as excinfo:
            call()
        assert "solver='pycycle'" in str(excinfo.value) and "f404[pycycle]" in str(excinfo.value)


@needs_rust
def test_rust_backend_design_verify_sweep_and_errors(tmp_path):
    eng = design(solver="rust")

    # verify.measure() works identically on RustBackend.
    measured = measure(solver="rust")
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

    # max_Tt7 below Tt6 raises MaxTt7TooLowError.
    with pytest.raises(MaxTt7TooLowError):
        design(DesignInputs(max_Tt7=1200.0), solver="rust")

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
        design(DesignInputs(fan_PR=2.63), solver="rust")

    # Pinned balance bound raises InfeasibleDesignError with canonical saturated name.
    with pytest.raises(InfeasibleDesignError) as excinfo:
        design(DesignInputs(mil_Tt4=2000.0), solver="rust")
    assert excinfo.value.code == "at_bound"
    assert excinfo.value.saturated

    with pytest.raises(InfeasibleDesignError) as excinfo_w:
        design(DesignInputs(fan_PR=2.4, hpc_PR=4.0), solver="rust")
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
                design(DesignInputs(), solver="rust")
            assert excinfo_b.value.saturated == (f"balance.{bal_name}",), (
                f"expected ('balance.{bal_name}',), got {excinfo_b.value.saturated}"
            )
    finally:
        F404CycleSpec.design_bounds = orig_bounds

    # Wet T7 below Tt6 reports 'target' (matching pyCycle).
    row_low_t7 = run_point(eng, mode="wet", alt=0.0, mach=0.001, dts=0.0, throttle=1200.0)
    assert not row_low_t7["converged"]
    assert row_low_t7["failure"] == "target"
