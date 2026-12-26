import Mathlib.Algebra.Order.Star.Real
import Mathlib.LinearAlgebra.Matrix.PosDef

/-! # The damped least-squares step (model of the fit step in `calibration.py`) -/

namespace CycleProofs

open Matrix

variable {m n : Type*} [Fintype m] [DecidableEq n]

/-- `JᵀJ + λI` is positive definite for `λ > 0`, whatever the rank of `J`. -/
theorem posDef_damped (J : Matrix m n ℝ) {lam : ℝ} (h : 0 < lam) :
    (Jᵀ * J + lam • (1 : Matrix n n ℝ)).PosDef := by
  have h1 : (Jᵀ * J).PosSemidef := by
    simpa [conjTranspose_eq_transpose_of_trivial] using posSemidef_conjTranspose_mul_self J
  rw [add_comm]
  exact (PosDef.one.smul h).add_posSemidef h1

/-- The full step `-(JᵀJ + λI)⁻¹ g` points downhill unless `g = 0`. This says nothing about the
step after it is clipped to the parameter bounds. -/
theorem descent [Fintype n] (J : Matrix m n ℝ) {lam : ℝ} (h : 0 < lam) {g : n → ℝ} (hg : g ≠ 0) :
    g ⬝ᵥ (-((Jᵀ * J + lam • (1 : Matrix n n ℝ))⁻¹ *ᵥ g)) < 0 := by
  have := (posDef_damped J h).inv.dotProduct_mulVec_pos hg
  simpa using this

end CycleProofs
