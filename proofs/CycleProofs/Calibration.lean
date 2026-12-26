import Mathlib.Algebra.Order.Star.Real
import Mathlib.Analysis.Convex.Basic
import Mathlib.Data.Matrix.Mul
import Mathlib.LinearAlgebra.Matrix.PosDef
import Mathlib.Tactic.FinCases
import Mathlib.Tactic.Positivity

/-! # The bounded least-squares step (model of `_bounded_step` in `calibration.py`)

`d` is a step in scaled coordinates and `K` is the set of steps that stay inside the parameter
bounds. `K` contains the zero step because the current point is inside them. -/

namespace CycleProofs

open Matrix

variable {m n : Type*} [Fintype m] [Fintype n]

omit [Fintype n] in
/-- `JᵀJ + λI` is positive definite for `λ > 0`, whatever the rank of `J`. -/
theorem posDef_damped [DecidableEq n] (J : Matrix m n ℝ) {lam : ℝ} (h : 0 < lam) :
    (Jᵀ * J + lam • (1 : Matrix n n ℝ)).PosDef := by
  have h1 : (Jᵀ * J).PosSemidef := by
    simpa [conjTranspose_eq_transpose_of_trivial] using posSemidef_conjTranspose_mul_self J
  rw [add_comm]
  exact (PosDef.one.smul h).add_posSemidef h1

/-- The local model of the cost, with `g` the gradient at the current point. -/
noncomputable def stepModel (A : Matrix n n ℝ) (g d : n → ℝ) : ℝ := g ⬝ᵥ d + (d ⬝ᵥ A *ᵥ d) / 2

/-- The sum of squares that `_bounded_step` passes to `lsq_linear`. `r` holds the weighted
residuals, `z` the scaled parameters, `reg` the regularization and `mu` the damping. -/
def stepCost (J : Matrix m n ℝ) (r : m → ℝ) (z : n → ℝ) (reg mu : ℝ) (d : n → ℝ) : ℝ :=
  (J *ᵥ d + r) ⬝ᵥ (J *ᵥ d + r) + reg * ((z + d) ⬝ᵥ (z + d)) + mu * (d ⬝ᵥ d)

/-- The code's sum of squares is twice `stepModel` plus a constant, with the code's gradient
`Jᵀr + reg z`. Both therefore have the same minimizers. -/
theorem stepCost_eq [DecidableEq n] (J : Matrix m n ℝ) (r : m → ℝ) (z : n → ℝ) (reg mu : ℝ)
    (d : n → ℝ) : stepCost J r z reg mu d = stepCost J r z reg mu 0 +
      2 * stepModel (Jᵀ * J + (reg + mu) • (1 : Matrix n n ℝ)) (Jᵀ *ᵥ r + reg • z) d := by
  have h1 : (Jᵀ *ᵥ r) ⬝ᵥ d = r ⬝ᵥ J *ᵥ d := by rw [mulVec_transpose, dotProduct_mulVec]
  have h2 : d ⬝ᵥ (Jᵀ * J) *ᵥ d = (J *ᵥ d) ⬝ᵥ (J *ᵥ d) := by
    rw [← mulVec_mulVec, dotProduct_mulVec, vecMul_transpose]
  simp only [stepCost, stepModel, add_mulVec, smul_mulVec, one_mulVec, dotProduct_add,
    add_dotProduct, smul_dotProduct, dotProduct_smul, smul_eq_mul, mulVec_zero, dotProduct_zero,
    zero_dotProduct, h1, h2, dotProduct_comm (J *ᵥ d) r, dotProduct_comm d z]
  ring

/-- Minimizing the model over the allowed steps gives a step that points downhill, unless it is
zero. -/
theorem bounded_descent {A : Matrix n n ℝ} (hA : A.PosDef) {g d : n → ℝ} {K : Set (n → ℝ)}
    (h0 : (0 : n → ℝ) ∈ K) (hmin : ∀ e ∈ K, stepModel A g d ≤ stepModel A g e) (hd : d ≠ 0) :
    g ⬝ᵥ d < 0 := by
  have h := hmin 0 h0
  have hp : 0 < d ⬝ᵥ A *ᵥ d := by simpa using hA.dotProduct_mulVec_pos hd
  simp only [stepModel, zero_dotProduct, dotProduct_zero] at h
  linarith

/-- If the best allowed step is zero, no allowed step points downhill. -/
theorem stationary_of_zero {A : Matrix n n ℝ} {g : n → ℝ} {K : Set (n → ℝ)} (hK : Convex ℝ K)
    (h0 : (0 : n → ℝ) ∈ K) (hmin : ∀ e ∈ K, stepModel A g 0 ≤ stepModel A g e) {e : n → ℝ}
    (he : e ∈ K) : 0 ≤ g ⬝ᵥ e := by
  by_contra hneg
  push Not at hneg
  set c := e ⬝ᵥ A *ᵥ e with hc
  -- a short enough step along `e` would lower the model
  obtain ⟨t, ht0, ht1, ht⟩ : ∃ t : ℝ, 0 < t ∧ t ≤ 1 ∧ t * c < -(g ⬝ᵥ e) := by
    have hq : 0 < |c| + 1 := by positivity
    have hs : 0 < -(g ⬝ᵥ e) / (2 * (|c| + 1)) := div_pos (by linarith) (by linarith)
    have ht0 := lt_min one_pos hs
    refine ⟨_, ht0, min_le_left _ _, ?_⟩
    have h1 : min 1 (-(g ⬝ᵥ e) / (2 * (|c| + 1))) * (2 * (|c| + 1)) ≤ -(g ⬝ᵥ e) :=
      (le_div_iff₀ (by linarith)).mp (min_le_right _ _)
    nlinarith [mul_le_mul_of_nonneg_left (le_abs_self c) ht0.le]
  have hte : t • e ∈ K := by simpa using hK h0 he (sub_nonneg.mpr ht1) ht0.le (by ring)
  have h := hmin _ hte
  simp only [stepModel, dotProduct_smul, mulVec_smul, smul_dotProduct, smul_eq_mul, ← hc,
    zero_dotProduct, dotProduct_zero] at h
  nlinarith

/-- The two results above for the code's sum of squares and its box of bounds. A nonzero step
points downhill, and a zero step means that no allowed step does. -/
theorem bounded_step_spec [DecidableEq n] (J : Matrix m n ℝ) (r : m → ℝ) {z lo hi d : n → ℝ}
    {reg mu : ℝ} (hdamp : 0 < reg + mu) (hz : z ∈ Set.Icc lo hi)
    (hmin : ∀ e, z + e ∈ Set.Icc lo hi → stepCost J r z reg mu d ≤ stepCost J r z reg mu e) :
    (d ≠ 0 → (Jᵀ *ᵥ r + reg • z) ⬝ᵥ d < 0) ∧
      (d = 0 → ∀ e, z + e ∈ Set.Icc lo hi → 0 ≤ (Jᵀ *ᵥ r + reg • z) ⬝ᵥ e) := by
  set K : Set (n → ℝ) := {e | z + e ∈ Set.Icc lo hi}
  have h0 : (0 : n → ℝ) ∈ K := by simpa [K] using hz
  have hK : Convex ℝ K := (convex_Icc lo hi).translate_preimage_right z
  have hm : ∀ e ∈ K, stepModel (Jᵀ * J + (reg + mu) • (1 : Matrix n n ℝ)) (Jᵀ *ᵥ r + reg • z) d ≤
      stepModel (Jᵀ * J + (reg + mu) • (1 : Matrix n n ℝ)) (Jᵀ *ᵥ r + reg • z) e := by
    intro e he
    have h := hmin e he
    rw [stepCost_eq J r z reg mu d, stepCost_eq J r z reg mu e] at h
    linarith
  refine ⟨bounded_descent (posDef_damped J hdamp) h0 hm, ?_⟩
  rintro rfl e he
  exact stationary_of_zero hK h0 hm he

/-- Clipping the full step to the bounds can turn it uphill. The full step is `(-2, 1)`, and
stopping its first entry at `-1/2` leaves a step with positive slope. `calibration_test.py` uses the
same numbers. -/
theorem clip_uphill : ∃ (A : Matrix (Fin 2) (Fin 2) ℝ) (g d : Fin 2 → ℝ), A.PosDef ∧ A *ᵥ d = -g ∧
    0 < g ⬝ᵥ ![max (d 0) (-1 / 2), d 1] := by
  refine ⟨!![2, 3; 3, 5], ![1, 1], ![-2, 1], ?_, ?_, ?_⟩
  · refine PosDef.of_dotProduct_mulVec_pos
      (by ext i j; fin_cases i <;> fin_cases j <;> simp) fun x hx => ?_
    have : 0 < (x 0 + x 1) ^ 2 + (x 0 + 2 * x 1) ^ 2 := by
      by_contra h
      have h1 : x 0 + x 1 = 0 := by nlinarith [sq_nonneg (x 0 + x 1), sq_nonneg (x 0 + 2 * x 1)]
      have h2 : x 0 + 2 * x 1 = 0 := by
        nlinarith [sq_nonneg (x 0 + x 1), sq_nonneg (x 0 + 2 * x 1)]
      exact hx (by ext i; fin_cases i <;> simp <;> linarith)
    simp [mulVec, dotProduct, Fin.sum_univ_two]; nlinarith
  · ext i; fin_cases i <;> simp [mulVec, dotProduct, Fin.sum_univ_two] <;> norm_num
  · simp [dotProduct, Fin.sum_univ_two]; norm_num

end CycleProofs
