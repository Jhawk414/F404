# Unscheduled ideas

Two ideas from the original improvements roadmap are still open. The rest of that
roadmap has shipped, and its text is in `git log --follow -- docs/improvements/IMPROVEMENTS.md`.
Scheduled work is in the [GitHub issues](https://github.com/Jhawk414/F404/issues), in the
order given in [`HANDOFF.md`](../../HANDOFF.md#next-work).

## Envelope coverage plot

A script that plots the points a deck covers, from the CSVs in `deck/`:

- temperature offset on the x-axis and altitude on the y-axis, with one panel per
  Mach number;
- colour for the power setting;
- failed points drawn with their own marker, since leaving them out would overstate
  coverage.

## Solver log beside each deck

Each sweep saves its settings next to the deck, but not how the solver converged.
Saving Newton iterations and final residuals per point would show how each row was
reached. `diagnostics=True` in `f404.studio` already collects both for studies.
