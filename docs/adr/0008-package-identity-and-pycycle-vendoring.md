# ADR-0008: Package identity (`f404`), PEP 621 packaging, and pyCycle vendoring

**Status:** Accepted. Decision 3 was superseded on 2026-12-22 by [Option C](#addendum-2026-12-22-depend-on-om-pycycle-option-c). `om-pycycle` has been the optional extra `f404[pycycle]` since [ADR-0019](0019-rust-solver-packaging.md).
**Date:** 2026-12-06
**Deciders:** @Jhawk414
**Issues:** [#80](https://github.com/Jhawk414/F404/issues/80), [#100](https://github.com/Jhawk414/F404/issues/100).

## Context

`setup.py` previously installed this repository under upstream pyCycle's PyPI distribution name, `om-pycycle`, and parsed its version from the vendored `pycycle/__init__.py` (`4.4.1-dev`). That caused three problems:

1. **Silent package replacement.** `pip` treated this repository and upstream `om-pycycle` as the same distribution. Installing `om-pycycle` into the same environment caused `pip` to replace the vendored `pycycle/` with upstream `4.4.0` and uninstall `f404` without error. Upstream `4.4.0` lacks the `ThermoAdd` `.item()` fix (`OpenMDAO/pyCycle#117`), so it crashes on OpenMDAO `3.42+`.
2. **Wrong reported identity and version.** `pip show` and `pip list` reported `om-pycycle 4.4.1.dev0` instead of this repository's release (`0.5.0`), and `f404` exposed no `__version__`.
3. **Blocked PyPI publishing.** The package could not be published to PyPI under `om-pycycle`, which OpenMDAO owns.

The vendored `pycycle/` directory differs from its fork point (upstream `d1dda5f`, the `4.4.0` merge) in four files:

| File | Change | Upstream status |
|---|---|---|
| `thermo/tabular/thermo_add.py` | `.item()` fix for NumPy 2 / OpenMDAO 3.42 | Merged as `OpenMDAO/pyCycle#117` on 2026-05-20; not on PyPI yet |
| `thermo/static_ps_resid.py` | Silenced a debug `print` in `PsResid` | Local only |
| `elements/test/test_bleed_out.py` | Cherry-picked upstream test fix | Upstream |
| `viewers.py` | Formatting | Upstream rewrote this file since |

The `PsResid._ps_guess_cache` fix lives in `f404` (`restore_anchor()`), not in the vendored copy (reported upstream as `OpenMDAO/pyCycle#125` with a fix in `#126`).

Upstream status was checked on 2026-12-06: both GitHub (`OpenMDAO/pyCycle`) and PyPI (`om-pycycle`) remain at `4.4.0` (~1 year old), with no release containing `#117` or `#126`.

## Decision

1. **Give `f404` its own distribution identity and PEP 621 metadata (Option 2).**
   - Migrate all package metadata to `[project]` in `pyproject.toml` with `name = "f404"` and delete `setup.py`.
   - Use `setuptools>=77` (with PEP 639 `license = "Apache-2.0"` and `license-files = ["LICENSE.txt"]`) and `setuptools-scm>=8`.
   - Preserve the `[test]` and `[all]` extras, the `f404 = "f404.cli:main"` console script, and `verify_reference.json` plus the vendored `pycycle` test/tabular data files in `[tool.setuptools.package-data]`.

2. **Derive the version from `v*` git tags via `setuptools-scm`.**
   - Configure `[tool.setuptools_scm]` with `git_describe_command = ["git", "describe", "--dirty", "--tags", "--long", "--match", "v[0-9]*"]` so `setuptools-scm` reads F404's `v0.x.y` tags and ignores upstream pyCycle's bare `X.Y.Z` tags (`1.0`–`4.4.0`), with `fallback_version = "0.0.0.dev0"` as the single unknown-version sentinel.
   - Include `.git_archival.txt` with `export-subst` in `.gitattributes` so tagged `git archive` / GitHub release source tarballs preserve the release version rather than falling back to `0.0.0.dev0`.
   - Set `include-package-data = false` under `[tool.setuptools]` and prune repository-only directories (`docs/`, `deck/`, `AGENTS/`, `example_cycles/`, `tests/`, `pycycle/docs/`) in `MANIFEST.in` so wheels and sdists ship only package code and declared `package-data`.
   - Expose `f404.__version__` via stdlib `importlib.metadata.version('f404')` with a `PackageNotFoundError` fallback to `'0.0.0.dev0'` so running `pytest` directly from a source checkout without a prior install continues to work.
   - Update CI workflows to use `fetch-depth: 0` on `actions/checkout` so `setuptools-scm` can read release tags in CI.

3. **Keep vendoring `pycycle/` at the repo root for now (Option A).**
   - Explicitly map both top-level packages in `[tool.setuptools.package-dir]` (`f404 = "src/f404"`, `pycycle = "pycycle"`) and list all 14 packages in `[tool.setuptools].packages`.
   - Revisit moving to a PyPI dependency on `om-pycycle` (**Option C**) once upstream `OpenMDAO/pyCycle` publishes a PyPI release `> 4.4.0` that includes `OpenMDAO/pyCycle#117`.

## Options Considered

### 1. Package metadata and build configuration

#### Option 1: Rename and version in `setup.py`

| Dimension | Assessment |
|---|---|
| Complexity | Low (~30 min) |
| Standards alignment | Legacy (`setup.py` alongside `pyproject.toml`) |
| Maintainability | Splits build/test config across two files |

**Pros:** Minimal diff.
**Cons:** Retains `setup.py` alongside `pyproject.toml`, still needs manual version wiring or `setuptools_scm` configuration, and leaves package metadata outside PEP 621.

#### Option 2: Migrate metadata to PEP 621 `pyproject.toml` and delete `setup.py` (Chosen)

| Dimension | Assessment |
|---|---|
| Complexity | Low (~1 hr) |
| Standards alignment | PEP 621 / PEP 639 single-file configuration |
| Maintainability | Single source of truth for packaging, dependencies, and `pytest` |

**Pros:** Consolidates packaging and `pytest` configuration into `pyproject.toml`, uses `setuptools-scm` so `v*` git tags are the single version source, and removes legacy `setup.py`.
**Cons:** Requires `fetch-depth: 0` in CI checkouts for `setuptools-scm` and a one-time `pip uninstall om-pycycle` on existing developer checkouts.

---

### 2. Vendoring `pycycle/`

#### Option A: Keep vendoring `pycycle/` at repo root (Chosen)

| Dimension | Assessment |
|---|---|
| Complexity | None |
| Risk | Low — zero changes to 107 upstream files |
| Namespace isolation | Top-level `pycycle` still collides if upstream `om-pycycle` shares the same venv |

**Pros:** Zero churn on vendored code; keeps `#117` and silenced `PsResid` print working today; easy to delete `pycycle/` later when upstream releases.
**Cons:** Installing upstream `om-pycycle` into the same non-editable virtual environment overwrites the vendored `pycycle/` files in place without warning (reinstating `4.4.0` without `#117`), and `pip uninstall om-pycycle` then deletes `pycycle/` entirely, leaving `f404` installed metadata-wise but broken with `ModuleNotFoundError: No module named 'pycycle.api'` until `f404` is reinstalled. A dedicated virtual environment avoids this.

#### Option B: Namespace-vendor under `f404._vendor.pycycle`

| Dimension | Assessment |
|---|---|
| Complexity | High (0.5–1 day; rewrite ~300 absolute `pycycle` imports across 107 files) |
| Risk | High — repeated merge conflicts on any upstream sync |
| Namespace isolation | Complete |

**Pros:** Eliminates top-level `pycycle` namespace collision even in shared environments.
**Cons:** Disproportionate churn across 107 vendored files for a temporary vendoring arrangement.

#### Option C: Delete `pycycle/` and depend on `om-pycycle` from PyPI (Deferred)

| Dimension | Assessment |
|---|---|
| Complexity | Low–Medium (1–2 hr once unblocked) |
| Blocker | Upstream `om-pycycle` `4.4.0` on PyPI lacks `#117` (crashes on OpenMDAO `3.42+`) |

**Pros:** Eliminates all vendored upstream code and CI duplication.
**Cons:** Blocked until upstream `OpenMDAO/pyCycle` publishes a PyPI release newer than `4.4.0` containing `#117`.

## Trade-off Analysis

Option 2 + Option A resolves all three distribution-level problems immediately (distribution identity `f404`, accurate tag-derived versioning, and unblocking future PyPI publication) without touching 107 vendored files. The accepted trade-off is that co-installing upstream `om-pycycle` in the same virtual environment preserves `f404`'s own distribution metadata and `src/f404` code, not the shared `pycycle/` directory: `pip install om-pycycle` overwrites vendored `pycycle/` in place without warning (dropping `#117`), and `pip uninstall om-pycycle` removes `pycycle/` completely until `f404` is reinstalled. A dedicated virtual environment prevents that collision until Option C becomes viable.

## Consequences

- **Easier:** `pip show f404` and `f404.__version__` report F404's own version; `pip install om-pycycle` no longer removes the `f404` distribution itself; all build and test configuration lives in `pyproject.toml`.
- **Changed for existing checkouts:** Developers upgrading an existing local environment must run `pip uninstall om-pycycle` once before `pip install -e ".[all]"`.
- **Same-venv `om-pycycle` limitation:** Do not install or uninstall `om-pycycle` inside an `f404` environment, as it overwrites or deletes the shared `pycycle/` files on disk.
- **To revisit (Option C):** Re-evaluate deleting `pycycle/` and depending on `om-pycycle>=<next release>` once `OpenMDAO/pyCycle` publishes a PyPI release `> 4.4.0` that includes `#117` (at which point `f404` will also silence the `PsResid` print externally, and note `#126` if not yet released).

## Action Items

1. [x] Verify upstream `OpenMDAO/pyCycle` GitHub/PyPI release status (`4.4.0`, lacks `#117`).
2. [x] Migrate packaging to PEP 621 `pyproject.toml`, expose `f404.__version__`, and delete `setup.py`.
3. [x] Update CI workflows (`fetch-depth: 0`) and packaging tests in `tests/cli_test.py`.
4. [x] Verify editable install, non-editable wheel/sdist build, `git archive` version, `om-pycycle` co-install behavior, `f404 verify`, and fast tests in fresh venvs.
5. [x] Update `README.md`, `docs/architecture.md`, `CITATION.cff` (`0.5.1`), and `AGENTS/HANDOFF_06Dec26.md`.
6. [ ] Tag `v0.5.1` on `main` after merge.

## Addendum (2026-12-22): depend on `om-pycycle` (Option C)

`om-pycycle` 4.4.1 was released on 2026-12-22 with every functional fix the vendored copy carried, so F404 now requires `om-pycycle>=4.4.1` and `pycycle/` is deleted.

| Vendored change | In 4.4.1 |
|---|---|
| `thermo/tabular/thermo_add.py` `.item()` fix | Yes, `OpenMDAO/pyCycle#117` |
| `thermo/cea/props_rhs.py`, `props_calcs.py` scalar `n_moles` | Yes, `OpenMDAO/pyCycle#130` (indexes with `[0]`; also replaces `np.complex`, [#93](https://github.com/Jhawk414/F404/issues/93)) |
| `elements/test/test_bleed_out.py` | Yes |
| `PsResid` debug `print` silenced | No. `engine_model.py` shadows `print` in that one module |
| `viewers.py` formatting | No. Dropped; F404 prints through `printer.py` |

- **`PsResid` caches:** `OpenMDAO/pyCycle#126` replaced `_ps_guess_cache` with checks on the model's own vectors. Restoring the output vector is now enough for history-free solves, so `Engine.ps_guesses` and the cache snapshots in `problems.py` and `studio/session.py` are removed. The tests for [#59](https://github.com/Jhawk414/F404/issues/59) and worker parity still pass bit for bit.
- **Results:** `f404 verify` matches the shipped reference to about 1e-13. On a 288-point grid (6 Mach, 2 altitudes, 3 temperature offsets, 4 power levels, dry and wet) every point that converged before still does, within 1e-9 relative on `Fn`, `TSFC`, `W` and `BPR`. One more dry point converges.
- **Upstream changes F404 doesn't use:** the `CoolingCalcs` fixes (`OpenMDAO/pyCycle#123`) affect `TurbineCooling`; F404 sets its bleed fractions directly.
- **CI:** `pycycle_test_workflow.yml` is deleted with the library it tested, along with the `testflo` and `parameterized` test extras.
- **Upgrading:** a non-editable F404 0.9.0 or older owns `pycycle/` files. `pip` installs `om-pycycle` first and then removes the old F404, which deletes them. Run `pip uninstall f404` before upgrading. Editable installs only need `uv sync`.
- **Local pyCycle patches are no longer possible.** Combustion efficiency ([#35](https://github.com/Jhawk414/F404/issues/35)) needs either a release with `OpenMDAO/pyCycle#128`, still open, or an F404 element.
