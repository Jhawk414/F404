"""Tests for .gtgas, atmosphere, and component map loading and validation."""

import json
from pathlib import Path
import struct

import numpy as np
import pytest

from cycle_solver import (
    AtmosphereTable,
    GasTable,
    SolveError,
    load_atmosphere,
    load_gas_table,
    load_maps,
    write_gtgas,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TEST_GAS = FIXTURES / "air_jeta_test_only.gtgas"
TEST_ATM = FIXTURES / "atm_us1976.json"
TEST_MAPS = FIXTURES / "turbojet_maps.json"


def test_fixture_is_small_and_marked_test_only():
    assert TEST_GAS.stat().st_size < 50_000
    tb = load_gas_table(TEST_GAS)
    assert tb.test_only is True
    assert "pyCycle" in tb.attribution
    assert "Apache" in tb.attribution
    assert tb.grid_sizes[0] >= 2 and tb.grid_sizes[1] >= 2 and tb.grid_sizes[2] >= 2


def test_missing_gas_table_raises_without_fallback(monkeypatch):
    monkeypatch.delenv("GAS_TABLE_PATH", raising=False)
    with pytest.raises(FileNotFoundError, match="export_pycycle_data.py"):
        load_gas_table(None)


def test_gtgas_round_trip_bit_exact(tmp_path):
    far = np.array([0.0, 0.025, 0.05], dtype="<f8")
    p = np.array([1.0e4, 1.0e5, 1.0e6], dtype="<f8")
    t = np.array([250.0, 500.0, 1000.0, 2000.0], dtype="<f8")
    props = ["h", "S", "gamma", "Cp", "Cv", "rho", "R"]
    rng = np.random.default_rng(7)
    values = rng.uniform(1.0, 100.0, size=(len(far), len(p), len(t), len(props)))
    # Ensure h(T) and S(T) are strictly increasing along T on grid slices
    # and in the FAR extrapolation band (far_extrap_limit = 0.068).
    dh = np.cumsum(values[0:1, :, :, 0], axis=2)
    ds = np.cumsum(values[0:1, :, :, 1], axis=2)
    far_scale = (1.0 + 0.05 * far)[:, None, None]
    values[:, :, :, 0] = dh * far_scale
    values[:, :, :, 1] = ds * far_scale

    out = tmp_path / "roundtrip.gtgas"
    write_gtgas(
        out,
        far=far,
        p=p,
        t=t,
        values=values,
        properties=props,
        units={"h": "J/kg"},
        source_library="unit_test",
        source_version="0.0.0",
        source_sha256="abc123",
        far_extrap_limit=0.068,
        attribution="Unit test fixture",
        test_only=True,
    )
    loaded = load_gas_table(out)
    assert np.array_equal(loaded.far_axis(), far)
    assert np.array_equal(loaded.p_axis(), p)
    assert np.array_equal(loaded.t_axis(), t)
    assert np.array_equal(loaded.values_flat(), values.ravel())
    assert loaded.source_sha256 == "abc123"
    assert len(loaded.payload_sha256) == 64


def test_gtgas_rejects_tampered_payload(tmp_path):
    data = bytearray(TEST_GAS.read_bytes())
    data[-1] ^= 0x01
    bad = tmp_path / "tampered.gtgas"
    bad.write_bytes(data)
    with pytest.raises(SolveError) as exc:
        GasTable.from_file(str(bad))
    assert exc.value.code == "bad_input"
    assert "SHA-256" in exc.value.reason


def test_gtgas_rejects_bad_magic_and_version(tmp_path):
    raw = bytearray(TEST_GAS.read_bytes())
    bad_magic = bytearray(raw)
    bad_magic[0:4] = b"NOPE"
    p_magic = tmp_path / "bad_magic.gtgas"
    p_magic.write_bytes(bad_magic)
    with pytest.raises(SolveError) as exc:
        GasTable.from_file(str(p_magic))
    assert exc.value.code == "bad_input"

    bad_ver = bytearray(raw)
    bad_ver[4:8] = struct.pack("<I", 99)
    p_ver = tmp_path / "bad_ver.gtgas"
    p_ver.write_bytes(bad_ver)
    with pytest.raises(SolveError) as exc:
        GasTable.from_file(str(p_ver))
    assert exc.value.code == "bad_input"


def test_gtgas_rejects_non_monotonic_axis(tmp_path):
    far = [0.0, 0.05]
    p = [1e5, 5e4]  # decreasing
    t = [300.0, 600.0]
    props = ["h", "S", "gamma", "Cp", "Cv", "rho", "R"]
    vals = np.ones((2, 2, 2, len(props)))
    out = tmp_path / "nonmono.gtgas"
    write_gtgas(
        out,
        far=far,
        p=p,
        t=t,
        values=vals,
        properties=props,
        units={},
        source_library="unit_test",
        source_version="0.0.0",
        source_sha256="none",
        test_only=True,
    )
    with pytest.raises(SolveError) as exc:
        GasTable.from_file(str(out))
    assert exc.value.code == "bad_input"
    assert "increasing" in exc.value.reason


def _array_args(tb):
    """``GasTable.from_arrays`` arguments that rebuild ``tb``."""
    header = tb.header()
    shape = (*header.pop("grid_sizes"), len(header["properties"]))
    del header["payload_sha256"]
    return dict(header, far=tb.far_axis(), p=tb.p_axis(), t=tb.t_axis(),
                values=tb.values_flat().reshape(shape))


def test_from_arrays_matches_from_file_bit_for_bit():
    from_file = load_gas_table(TEST_GAS)
    args = _array_args(from_file)
    # A Fortran-ordered array holds the same table, so it must give the same payload.
    for values in (args["values"], np.asfortranarray(args["values"])):
        built = GasTable.from_arrays(**dict(args, values=values))
        assert built.header() == from_file.header()
        for axis in ("far_axis", "p_axis", "t_axis", "values_flat"):
            assert getattr(built, axis)().tobytes() == getattr(from_file, axis)().tobytes()
    with pytest.raises(ValueError, match="values shape"):
        GasTable.from_arrays(**dict(args, values=args["values"][:, :, 1:]))


def _set(name, index, value):
    def edit(args):
        args[name][index] = value
    return edit


@pytest.mark.parametrize("edit, reason", [
    (_set("p", 1, 0.0), "axis is not strictly increasing"),
    (_set("t", 0, np.nan), "non-finite axis value"),
    (_set("values", (0, 0, 0, 5), np.inf), "non-finite value"),
    (_set("values", (0, 0, 1, 0), -1e9), "enthalpy h(T) is not strictly increasing at FAR[0]"),
    (_set("values", (0, 0, 1, 1), -1e9), "entropy S(T) is not strictly increasing at FAR[0]"),
    (lambda a: a["units"].update(P="psi"), "unsupported unit 'psi'"),
    (lambda a: a["properties"].__setitem__(0, "enthalpy"), "missing required property 'h'"),
    (lambda a: a.update(far_extrap_limit=0.0), "far_extrap_limit must be finite"),
    (lambda a: a.update(far_extrap_limit=1e6), "at FAR=far_extrap_limit"),
])
def test_from_arrays_and_from_file_reject_the_same_tables(tmp_path, edit, reason):
    args = _array_args(load_gas_table(TEST_GAS))
    edit(args)
    out = write_gtgas(tmp_path / "gas_table", **args)  # named like the from_arrays label
    with pytest.raises(SolveError) as from_file:
        GasTable.from_file(str(out))
    with pytest.raises(SolveError) as from_arrays:
        GasTable.from_arrays(**args)
    assert reason in from_arrays.value.reason
    for attr in ("code", "variable", "reason"):
        assert getattr(from_arrays.value, attr) == getattr(from_file.value, attr)


def test_atmosphere_and_maps_load_and_validate(tmp_path):
    atm = load_atmosphere(TEST_ATM)
    lo, hi = atm.alt_bounds
    assert lo <= 0.0 < hi

    bad_atm = tmp_path / "bad_atm.json"
    bad_atm.write_text(
        json.dumps({"format_version": 1, "alt": [0.0, 100.0], "T_c": [1.0], "P_c": [1.0]}),
        encoding="utf-8",
    )
    with pytest.raises(SolveError):
        AtmosphereTable.from_file(str(bad_atm))

    maps = load_maps(TEST_MAPS)
    assert "AXI5" in maps and "LPT2269" in maps
    assert maps["AXI5"].kind == "compressor"
    assert maps["LPT2269"].kind == "turbine"


def test_load_maps_rejects_bad_version_nan_axis_and_3d(tmp_path):
    base = json.loads(TEST_MAPS.read_text(encoding="utf-8"))

    bad_ver = dict(base, format_version=99)
    p = tmp_path / "bad_ver.json"
    p.write_text(json.dumps(bad_ver), encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p)
    assert exc.value.code == "bad_input"

    bad_axis = json.loads(json.dumps(base))
    nc = bad_axis["maps"]["AXI5"]["axes"]["NcMap"]
    nc[0], nc[1] = nc[1], nc[0]
    p2 = tmp_path / "bad_axis.json"
    p2.write_text(json.dumps(bad_axis), encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p2)
    assert exc.value.code == "bad_input"

    bad_nan = json.loads(json.dumps(base))
    bad_nan["maps"]["AXI5"]["tables"]["effMap"][0][0] = None
    p3 = tmp_path / "bad_nan.json"
    p3.write_text(json.dumps(bad_nan), encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p3)
    assert exc.value.code == "bad_input"

    bad_3d = json.loads(json.dumps(base))
    bad_3d["maps"]["AXI5"]["tables"]["effMap"] = [bad_3d["maps"]["AXI5"]["tables"]["effMap"]]
    p4 = tmp_path / "bad_3d.json"
    p4.write_text(json.dumps(bad_3d), encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p4)
    assert exc.value.code == "bad_input"

    bad_stall = json.loads(json.dumps(base))
    bad_stall["maps"]["AXI5"]["rline_stall"] = 50.0
    p5 = tmp_path / "bad_stall.json"
    p5.write_text(json.dumps(bad_stall), encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p5)
    assert exc.value.code == "bad_input"
    assert "rline_stall" in exc.value.variable

    empty_maps = dict(base, maps={})
    p6 = tmp_path / "empty_maps.json"
    p6.write_text(json.dumps(empty_maps), encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p6)
    assert exc.value.code == "bad_input"

    extra_key = dict(base, unexpected=123)
    p7 = tmp_path / "extra_key.json"
    p7.write_text(json.dumps(extra_key), encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p7)
    assert exc.value.code == "bad_input"

    axi_json = json.dumps(base["maps"]["AXI5"])
    dup_json = f'{{"format_version": 1, "maps": {{"AXI5": {axi_json}, "AXI5": {axi_json}}}}}'
    p8 = tmp_path / "dup_key.json"
    p8.write_text(dup_json, encoding="utf-8")
    with pytest.raises(SolveError) as exc:
        load_maps(p8)
    assert exc.value.code == "bad_input"
    assert "duplicate" in exc.value.reason
