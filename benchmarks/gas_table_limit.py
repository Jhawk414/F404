"""Compare the proved interpolation limit with the measured CEA error of the F404 gas table.

The limit is ``table_error_le_sq`` in ``proofs/CycleProofs/Interpolation.lean``. Its curvatures are
estimated here from CEA second differences, so they are not proved. Prints the table in
``proofs/README.md`` (about 20 s)::

    python -W ignore benchmarks/gas_table_limit.py
"""
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from itertools import product

import numpy as np
import openmdao.api as om
from pycycle.api import CEA_AIR_COMPOSITION
from pycycle.thermo.cea.species_data import janaf
from pycycle.thermo.thermo import Thermo, ThermoAdd

from f404.gas_table import load_f404_gas_table

TABLE = load_f404_gas_table()
AXES = [TABLE[k] for k in ("FAR", "P", "T")]
PROPS = {"h, J/kg": TABLE["h"], "S, J/(kg K)": TABLE["S"]}
PRESSURES = (2e4, 1e5, 6e5, 3.5e6)                  # Pa
AIR_T = (205.0, 290.0, 450.0, 700.0, 980.0)         # K, inlet to HPC exit
BURNED_T = (620.0, 1000.0, 1500.0, 1900.0, 2150.0)  # K, mixer to burner exit; CEA stalls below 350 K
BURNED_FAR_CELLS = (0, 1, 3, 8, 14)


@lru_cache(maxsize=None)
def _model(fuel):
    """CEA at (P, T). Pure air has its own model: it holds no hydrogen, so the fuel model is singular."""
    prob, composition = om.Problem(reports=False), CEA_AIR_COMPOSITION
    if fuel:
        mix = prob.model.add_subsystem("mix", ThermoAdd(
            method="CEA", mix_mode="reactant",
            thermo_kwargs={"spec": janaf, "inflow_composition": CEA_AIR_COMPOSITION,
                           "mix_composition": "Jet-A(g)"}))
        composition = mix.output_port_data()
    prob.model.add_subsystem("cea", Thermo(
        mode="total_TP", fl_name="flow", method="CEA",
        thermo_kwargs={"spec": janaf, "composition": composition}))
    if fuel:
        prob.model.connect("mix.composition_out", "cea.composition")
    prob.setup()
    prob.set_solver_print(level=-1)
    if fuel:
        prob.set_val("mix.Fl_I:stat:W", 1.0, units="kg/s")
    return prob


@lru_cache(maxsize=None)
def cea(far, p, t):
    """Return CEA ``(h, S)`` in SI units."""
    prob = _model(far > 0.0)
    if far > 0.0:
        prob.set_val("mix.mix:ratio", far)
    prob.set_val("cea.P", p, units="Pa")
    prob.set_val("cea.T", t, units="degK")
    prob.run_model()
    return np.array([prob.get_val("cea.flow:h", units="J/kg").item(),
                     prob.get_val("cea.flow:S", units="J/kg/degK").item()])


def check_cell(cell):
    """Return ``(limit, largest error, largest grid-point mismatch)`` for h and S in one cell."""
    air = cell[0] is None
    index = (0, *cell[1:]) if air else cell
    lo = [float(ax[i]) for ax, i in zip(AXES, index)]
    hi = [float(ax[i + 1]) for ax, i in zip(AXES, index)]
    corners = [c for c in product((0, 1), repeat=3) if not (air and c[0])]

    def at(w):
        return cea(*(a + u * (b - a) for a, b, u in zip(lo, hi, w)))

    def node(c):
        return np.array([z[tuple(i + k for i, k in zip(index, c))] for z in PROPS.values()])

    limit = np.zeros(2)
    for axis in range(1 if air else 0, 3):
        largest = np.zeros(2)
        for c in (c for c in corners if c[axis] == 0):
            v = np.array([at([u if i == axis else c[i] for i in range(3)]) for u in (0, 0.25, 0.5, 0.75, 1)])
            d2 = 16.0 * (v[:-2] - 2.0 * v[1:-1] + v[2:])  # second derivative times width squared
            ends = 2.0 * d2[[0, 2]] - d2[1]               # extrapolated to both grid points
            largest = np.maximum(largest, np.abs(np.vstack([d2, ends])).max(axis=0))
        limit += largest / 8.0

    points = np.vstack([np.full(3, 0.5), np.random.default_rng(index).uniform(0.2, 0.8, (3, 3))])
    if air:
        points[:, 0] = 0.0
    error = np.max([
        np.abs(at(w) - sum(np.prod([u if k else 1.0 - u for u, k in zip(w, c)]) * node(c) for c in corners))
        for w in points], axis=0)
    mismatch = np.max([np.abs(at(c) - node(c)) for c in corners], axis=0)
    return limit, error, mismatch


def main():
    def below(axis, value):
        return int(np.searchsorted(AXES[axis], value)) - 1

    ps = [below(1, p) for p in PRESSURES]
    burned = [(i, j, below(2, t)) for i in BURNED_FAR_CELLS for j in ps for t in BURNED_T]
    regions = {
        "Air, 200 to 1,000 K": [(None, j, below(2, t)) for j in ps for t in AIR_T],
        "Burned gas, 600 to 2,200 K": [c for c in burned if c[0] > 0],
        "Burned gas, first FAR cell": [c for c in burned if c[0] == 0],
    }
    print("| Region | Cells | Property | Largest error | Limit in that cell | Highest error / limit |")
    print("| --- | ---: | --- | ---: | ---: | ---: |")
    worst_mismatch = np.zeros(2)
    with ProcessPoolExecutor(2) as pool:
        for region, cells in regions.items():
            limit, error, mismatch = (np.array(x) for x in zip(*pool.map(check_cell, cells, chunksize=5)))
            worst_mismatch = np.maximum(worst_mismatch, mismatch.max(axis=0))
            for k, prop in enumerate(PROPS):
                worst = error[:, k].argmax()
                has_limit = "first" not in region  # entropy curvature is unbounded as FAR -> 0
                ratio = (error[:, k] / limit[:, k]).max()
                print(f"| {region} | {len(cells)} | {prop} | {error[worst, k]:.3g} | "
                      + (f"{limit[worst, k]:.3g} | {ratio:.3f} |" if has_limit else "none | |"))
                assert not has_limit or ratio <= 1.0, (region, prop, ratio)
    print(f"\nLargest CEA mismatch at grid points: {worst_mismatch[0]:.2g} J/kg, {worst_mismatch[1]:.2g} J/(kg K)")


if __name__ == "__main__":
    main()
