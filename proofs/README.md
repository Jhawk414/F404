# Lean proofs of selected solver formulas

**You do not need Lean or Mathlib to use or develop `f404`.** `uv sync`, the `f404` command and
`solver/` never touch this folder. It matters only if you want to check or change a proof.

[Lean](https://lean-lang.org/) is a language in which a computer checks each step of a
mathematical proof. [Mathlib](https://github.com/leanprover-community/mathlib4) is its library of
existing mathematics. The files here prove that some formulas in the Rust solver and the
calibration fit are correct for real numbers.

## What the proofs do not cover

- **The code.** The definitions were copied from the Rust and Python by hand. If someone changes a
  formula in the code, no proof fails until the Lean copy changes too.
- **Rounding.** Computers use `f64`, not real numbers. The randomized test
  [`inversion_property.rs`](../solver/crates/cycle-core/tests/inversion_property.rs) samples the
  rounding error of the table inversion.
- **Convergence.** Nothing here says that Newton's method or the calibration fit reaches an answer.
- **SciPy.** The calibration theorems describe the exact minimizer inside the bounds, with total damping
  above zero. They do not show that `lsq_linear` finds it.
- **Table knots.** Slopes jump at grid lines, so the derivative theorems exclude them. The totals
  theorems also assume a differentiable residual and a nonsingular $R_x$.
- **CEA itself.** The interpolation limit assumes that the grid values are exact and that the curvature
  of the property in each cell is known. The curvatures
  [used below](#gas-table-limit-and-measured-error) are numerical estimates.
- **Component maps and full thermodynamic operations.** The 2-D map lookup is not modelled, and
  neither are operations such as `static_state` as a whole.
- **The real engine.** Correct formulas do not make the model match F404 test data.

## What is proved

| File | Theorem | Statement | Code |
| --- | --- | --- | --- |
| [`Inversion.lean`](CycleProofs/Inversion.lean) | `cell_spec` | The binary search returns a cell that contains the value. | `cell` in `thermo.rs` |
| | `loaderCheck_iff` | For one FAR and pressure cell, the loader's checks pass if and only if `h` and `S` increase with temperature at each blend up to the FAR limit. | `GasTable::from_bytes` in `data.rs` |
| | `temperature_inversion` | On such a table, each in-range `h` or `S` has exactly one temperature. | `Gas::inv` in `thermo.rs` |
| | `lookup_lookup` | `inv` undoes `at`, and `at` undoes `inv`, including at knots. | `Gas::at`, `Gas::inv` |
| | `hasDerivAt_lookup` | Between knots, the lookup has the slope of its cell. | `Gas::at` |
| [`Dual.lean`](CycleProofs/Dual.lean) | `Expr.hasDerivAt_dual` | Dual numbers carry a value and its derivative together. Their derivative is exact for programs built from add, subtract, multiply, divide, power, square root, exp, log, max and 1-D tables, away from knots, ties and domain edges. | `Dual` in `num.rs`, scalar operations in `tape.rs` |
| [`Interpolation.lean`](CycleProofs/Interpolation.lean) | `chord_error_le_sq` | Along one axis, linear interpolation is off by at most $M h^2 / 8$ in a cell of width $h$, where $M$ limits the size of the second derivative. | `Gas::at`, `Gas::node` in `thermo.rs` |
| | `table_error_le_sq` | For the full lookup, the limits for FAR, pressure and temperature add. | `Gas::at`, `Gas::node` |
| | `log_pressure_error_le` | For the ideal-gas term $-R \ln P$, the limit is $R (\Delta P / P_0)^2 / 8$, with $P_0$ the lower pressure of the cell. | none |
| [`Totals.lean`](CycleProofs/Totals.lean) | `hasFDerivAt_total` | Outputs of a converged solve have derivative $y_u - y_x R_x^{-1} R_u$. | `eval_at` in `solve.rs` |
| | `hasFDerivAt_through_design` | The off-design derivative is the size block times the DESIGN derivative, plus the direct block. | `through_design` in `engine.py` |
| | `hasDerivAt_root_newton` | One Newton step on dual numbers, taken at a scalar root, gives the root's exact derivative. | `static_state`, `flight` in `thermo.rs` |
| [`Calibration.lean`](CycleProofs/Calibration.lean) | `posDef_damped` | $J^T J + \lambda I$ is positive definite for $\lambda > 0$. | `_bounded_step` in `calibration.py` |
| | `stepCost_eq` | The sum of squares the code minimizes equals twice the local model of the cost, plus a constant. | `_bounded_step` in `calibration.py` |
| | `bounded_descent` | A nonzero step that minimizes the model inside the bounds points downhill. | `_bounded_step` |
| | `stationary_of_zero` | If that step is zero, no step inside the bounds points downhill. | `_bounded_step` |
| | `bounded_step_spec` | The last two results, stated for the code's sum of squares and box of bounds. | `_bounded_step` |
| | `clip_uphill` | An exact example where clipping the full step to the bounds points uphill. | `calibration_test.py` |

## Gas table limit and measured error

[`gas_table_limit.py`](../benchmarks/gas_table_limit.py) compares the limit in `table_error_le_sq` with
CEA for `air_jeta_f404.npz`, the table that F404 ships. It samples 120 cells between 20 kPa and
3.5 MPa, at the centre and three random points of each. In the 100 cells that have a limit, no measured error is above it.

| Region | Cells | Property | Largest error | Limit in that cell | Highest error / limit |
| --- | ---: | --- | ---: | ---: | ---: |
| Air, 200 to 1,000 K | 20 | h, J/kg | 13.9 | 14 | 1.000 |
| Air, 200 to 1,000 K | 20 | S, J/(kg K) | 0.237 | 0.373 | 0.635 |
| Burned gas, 600 to 2,200 K | 80 | h, J/kg | 1.32e+03 | 1.61e+03 | 0.994 |
| Burned gas, 600 to 2,200 K | 80 | S, J/(kg K) | 0.456 | 0.801 | 0.569 |
| Burned gas, first FAR cell | 20 | h, J/kg | 508 | none | |
| Burned gas, first FAR cell | 20 | S, J/(kg K) | 0.41 | none | |

- The limit uses curvatures estimated from CEA at five points per cell edge. The theorem is proved;
  these numbers are not.
- A ratio near 1 is expected for `h` at the centre of a cell, where the limit is exact for constant
  curvature. There is no margin left for a curvature that is estimated too low.
- The first FAR cell, 0 to 0.00086, has no limit. Its entropy contains terms like $x \ln x$ for the
  combustion products, and their second derivative grows without limit as FAR goes to zero. The
  theorem's assumption fails there, so the table lists only the measured error. Enthalpy has the same
  problem in hot gas, where some products dissociate: at 1,500 K and 2,150 K its second derivative
  was still growing at the smallest FAR checked, 0.00002. At 700 K it levels off, so a limit would be
  possible there, but the script does not give one.
- Burned gas below 600 K and air above 1,000 K are not covered. Below about 350 K the script cannot
  test burned gas, because its CEA solve stalls and `h` comes out 90 to 200 J/kg too low. The table is
  right there: from 161 K to 600 K its burned-gas `h` is within 1.4 J/kg of complete combustion to
  CO2 and H2O at all grid points. At its four lowest temperatures, 146.5 to 157.4 K, the table itself
  is off by up to 30 J/kg.
- At the grid points of the sampled cells, CEA rerun by the script differs from the table by up to 0.28 J/kg and
  0.00015 J/(kg K). The theorem does not count this difference, but the measured errors include it.
- For the pressure steps in this table, `log_pressure_error_le` gives 0.31 J/(kg K) in each cell for air.

## Set up from scratch

These steps are for macOS and Linux. You need `git`, `curl`, about 6.2 GB of free disk and a 0.9 GB download. These commands keep
everything inside the repo, in folders that git ignores. Run them from the repo root in one shell.

Install [elan](https://github.com/leanprover/elan), which manages Lean versions:

```bash
export ELAN_HOME="$PWD/.toolchains/elan"
export MATHLIB_CACHE_DIR="$PWD/.toolchains/mathlib-cache"
export PATH="$ELAN_HOME/bin:$PATH"
curl -sSf https://elan.lean-lang.org/elan-init.sh | sh -s -- -y --no-modify-path --default-toolchain none
```

Fetch Lean and the prebuilt Mathlib modules that these files import:

```bash
cd proofs
lake exe cache get CycleProofs
```

Keep the `CycleProofs` argument. Without it, the command fetches all of Mathlib, which unpacks to
7.3 GB instead of 2.3 GB. If the shell cannot find `lake`, rerun the `export` lines.

Measured from an empty folder on an Apple M5 Mac:

| Part | Download | On disk | Time |
| --- | ---: | ---: | ---: |
| Lean 4.37.1 | 690 MB | 3.3 GB | 25 s |
| Mathlib source and prebuilt modules | about 210 MB | 2.9 GB | 47 s |
| Building the proofs | none | 15 MB | 7 s |

## Check the proofs

```bash
lake build
lake env lean Axioms.lean
```

`lake build` checks each proof. It prints many warnings about the "module system", which you can
ignore.

`Axioms.lean` lists the axioms, or unproved assumptions, behind each theorem. A good line looks
like this:

```text
CycleProofs.lookup_lookup: [propext, Classical.choice, Quot.sound]
```

Those three are Lean's standard axioms. The command fails on any other. `sorryAx` means a proof is
unfinished, and `lake build` only warns about that, so run both commands. CI does the same when
`proofs/` changes.

The Rust test for rounding needs the Rust toolchain but not Lean:

```bash
cargo test --manifest-path ../solver/Cargo.toml -p cycle-core --test inversion_property -- --nocapture
```

It checks 1,500 random tables. Two effects of rounding show up in its output:

- At the first or last temperature of a table, `inv` can refuse a value that `at` just returned.
  This happened in 54 of 7,284 end-of-table cases with plain numbers. In 742 others, `inv` accepted
  the value with plain numbers but refused it with dual numbers. `Dual` divides as `a * (1 / b)`, so
  its FAR and pressure weights, and the range `inv` checks against, can differ in the last digit. No
  case inside a table was refused.
- Exactly on a knot, a lookup and its inverse can round into neighbouring cells and mix their
  slopes. This happened in 251 of 23,204 knot cases.

## Change a formula

When you change a formula in the code, change its Lean copy in the same PR. To see a proof fail,
open `CycleProofs/Dual.lean` and change the `+` in the derivative of `mul` to `-`:

```lean
def mul (a b : Dual) : Dual := ⟨a.v * b.v, a.d * b.v - a.v * b.d⟩
```

`lake build` then stops in `hasDerivAt_dual` with `unsolved goals` at `case mul`. The last lines show
the two sides that no longer match: the true derivative with `+`, and yours with `-`. Restore the
`+` and the build passes.

## Add a theorem

1. Put it in the file for that part of the solver. For a new file, add an `import` line to
   `CycleProofs.lean`, or neither `lake build` nor the axiom check will see it.
2. Copy the formula from the code as written, and name the function it models in the comment above.
3. Write `sorry` for a proof you have not finished. `lake build` accepts it, so you can work in
   steps.
4. Import the Mathlib modules you need rather than all of `Mathlib`. After adding one, run
   `lake exe cache get CycleProofs` again.
5. Run both commands from [Check the proofs](#check-the-proofs). `Axioms.lean` finds new theorems
   by itself.
6. Add a comment at the function in the code that names the theorem, and a row to the table above.

The Lean and Mathlib versions are pinned in `lean-toolchain`, `lakefile.toml` and
`lake-manifest.json`. Upgrade them together.

## Remove the downloads

From the repo root:

```bash
rm -rf proofs/.lake .toolchains/elan .toolchains/mathlib-cache
```
