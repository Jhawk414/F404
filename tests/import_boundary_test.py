"""Import-boundary tests ensuring non-pyCycle modules load without OpenMDAO/pyCycle (ADR-0019)."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"

_BLOCKED_IMPORT_SCRIPT = """
import importlib
import sys

class _BlockPyCycle:
    def find_spec(self, fullname, path, target=None):
        if fullname in ("openmdao", "pycycle") or fullname.startswith(("openmdao.", "pycycle.")):
            raise ModuleNotFoundError(f"blocked optional dependency: {fullname}", name=fullname)
        return None

sys.meta_path.insert(0, _BlockPyCycle())

modules = (
    "f404",
    "f404._constants",
    "f404._units",
    "f404.config",
    "f404.deck",
    "f404.compare_decks",
    "f404.backend",
    "f404.cycle_spec",
    "f404.gas_table",
    "f404.problems",
    "f404.sweep_full_envelope",
    "f404.sweep_utils",
    "f404.verify",
    "f404.cli",
    "f404.studio",
    "f404.studio.session",
    "f404.studio.study",
    "f404.studio.sensitivities",
    "f404.studio.calibration",
    "f404.studio.plot",
)
for name in modules:
    importlib.import_module(name)

leaked = [m for m in sys.modules if m in ("openmdao", "pycycle") or m.startswith(("openmdao.", "pycycle."))]
assert not leaked, f"unexpected OpenMDAO/pyCycle imports: {leaked}"

import f404.verify as verify
env = verify.versions()
assert "openmdao" not in env
assert {"python", "numpy", "scipy", "platform"} <= set(env)

from f404.backend import PyCycleBackend, get_backend
for call in (
    lambda: get_backend("pycycle"),
    lambda: PyCycleBackend().design(None),
    lambda: PyCycleBackend().versions(),
):
    try:
        call()
    except ImportError as exc:
        msg = str(exc)
        assert "f404[pycycle]" in msg, msg
        assert "uv sync --extra pycycle" in msg, msg
    else:
        raise AssertionError("expected ImportError when om-pycycle/openmdao are absent")

import f404.cli as cli
try:
    cli.main(["--help"])
except SystemExit as exc:
    assert exc.code == 0, exc.code
"""


def test_non_pycycle_modules_import_and_cli_help_run_without_openmdao_or_pycycle():
    env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
    proc = subprocess.run(
        [sys.executable, "-c", _BLOCKED_IMPORT_SCRIPT],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


def test_local_units_validation_and_conversion():
    from f404._units import convert_units, unit_scale, valid_units

    assert valid_units("lbf")
    assert valid_units("lbm/h/lbf")
    assert valid_units("Btu/lbm/degR")
    assert valid_units("degC")
    assert not valid_units("furlong")
    assert convert_units(32.0, "degF", "degC") == pytest.approx(0.0, abs=1e-10)
    assert unit_scale("degR", "degK") == pytest.approx(5.0 / 9.0, rel=1e-12)
    assert unit_scale("Btu/lbm/degR", "ft*lbf/(lbm*degR)") == pytest.approx(778.169262, rel=1e-6)
    with pytest.raises(ValueError, match="cannot convert"):
        convert_units(1.0, "lbf", "psi")


@pytest.mark.slow
def test_local_units_cover_all_native_deck_and_studio_columns(engine):
    from openmdao.utils.units import convert_units as om_convert_units
    from f404._units import unit_scale
    from f404.studio.sensitivities import _native_units
    from f404.sweep_utils import DECK_COLUMNS, F404_STUDIO_COLUMNS

    prob = engine.prob
    cache = {}
    all_cols = {**DECK_COLUMNS, **F404_STUDIO_COLUMNS}
    for pt in ("DESIGN", prob.model.od_pt):
        for name, spec in all_cols.items():
            if callable(spec):
                continue
            rel_path, default_units = spec
            if default_units is None:
                continue
            native = _native_units(prob, f"{pt}.{rel_path}", cache)
            if native is None or native == default_units:
                continue
            expected = float(om_convert_units(1.0, native, default_units) - om_convert_units(0.0, native, default_units))
            assert unit_scale(native, default_units) == pytest.approx(expected, rel=1e-8), (pt, name, native, default_units)
