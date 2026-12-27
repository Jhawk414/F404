# Testing

```bash
pytest tests                    # full suite, ~3 min with -n 4, several times that serially
pytest tests -m "not slow"      # structural and unit tests only, ~15 s
```

`pytest` needs no prior install. `pythonpath` in `pyproject.toml` puts `src/`
on the path. Tests of the Rust solver are skipped unless `f404._solver` is
built, and tests of pyCycle are skipped without `f404[pycycle]`.
`uv sync --extra all` provides both.

Name the solver in a test that checks one of them: `design(solver='pycycle')`. The
`engine` and `problem` fixtures are pyCycle, `rust_engine` is Rust, and
`solver_args` and `solver_engine` run a test on both. To test an installed wheel
instead of `src/`, run `pytest tests -o pythonpath=` in its environment.

## Layout

Each module has one `tests/<module>_test.py` ([#5](https://github.com/Jhawk414/F404/issues/5)).
Tests marked `slow` build and solve a full `om.Problem`, or repeat such a test on Rust. The rest call pure
functions or build a model without solving it. The baseline sizing checks and
the convergence regressions are all `slow`.

## CI

CI is defined in [`.github/workflows/f404_test_workflow.yml`](../.github/workflows/f404_test_workflow.yml)
([#31](https://github.com/Jhawk414/F404/issues/31)).

| Trigger | What runs |
|---|---|
| Pull request to `main` | `f404 verify` on both solvers and the fast tests (`-m "not slow"`). Then, from the built wheel without Rust, OpenMDAO or pyCycle: `verify`, `design`, `sweep` and the full suite, which skips the pyCycle tests. Last, `f404 verify --solver pycycle` from the wheel's `pycycle` extra. Ubuntu, Python 3.12 |
| Push to `main`, manual dispatch, or a PR with the `full-ci` label | The full suite on Ubuntu (3.9, 3.12) and macOS (3.12) |

[`wheels.yml`](../.github/workflows/wheels.yml) builds and checks the five
release wheels on pushes to `main`, `v*` tags, manual dispatch and PRs with the
`full-ci` label. [`solver_ci.yml`](../.github/workflows/solver_ci.yml) tests the Rust
crates and the parity benchmarks when `solver/` or the files it is checked
against change. [`proofs_ci.yml`](../.github/workflows/proofs_ci.yml) checks the
Lean proofs when `proofs/` changes.

A change that only touches Markdown or `docs/` runs no tests.
The exceptions are `deck/nomenclature.md` and `docs/calibration/`, which tests
read.

The maintainer adds the `full-ci` label when a PR is about to merge. Labelling a
PR skips the fast job and starts the full suite.

The driver and CLI are importable and covered. The remaining gaps are mostly
uncommon input and I/O errors, solver-failure paths and the one-line `__main__`
shims.
