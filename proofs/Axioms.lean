import CycleProofs
import Lean.Util.CollectAxioms
import Lean.Elab.Command

/-! Lists the axioms behind every theorem in `CycleProofs`, and fails if anything declared there
uses one outside Lean's standard three. An unfinished proof shows up as `sorryAx`. -/

open Lean Elab Command

run_cmd do
  let env ← getEnv
  let mut theorems := 0
  for (mod, data) in env.header.moduleNames.zip env.header.moduleData do
    if mod.getRoot == `CycleProofs then
      for name in data.constNames do
        let axioms ← liftCoreM (collectAxioms name)
        let extra := axioms.filter (· ∉ [``propext, ``Classical.choice, ``Quot.sound])
        unless extra.isEmpty do
          logError m!"{name} depends on {extra.toList}"
        if (← liftCoreM (findDeclarationRanges? name)).isSome &&
            env.find? name matches some (.thmInfo _) then
          theorems := theorems + 1
          logInfo m!"{name}: {axioms.toList}"
  if theorems == 0 then throwError "no theorems found in CycleProofs"
  logInfo m!"checked {theorems} theorems"
