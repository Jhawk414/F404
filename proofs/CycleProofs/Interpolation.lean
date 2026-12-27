import CycleProofs.Inversion
import Mathlib.Analysis.Convex.Deriv
import Mathlib.Analysis.SpecialFunctions.Log.Deriv

/-! # How far a table lookup is from the function behind the table

The gas table samples a function `f` of FAR, pressure and temperature at grid points.
`Gas::node` and `Gas::at` in `thermo.rs` interpolate linearly between them. These theorems limit the
difference inside one cell. They use the models `node` and `lerp` from `Inversion.lean`. -/

namespace CycleProofs

open Set

/-- The straight line through `(a, g a)` and `(b, g b)`. -/
noncomputable def chord (g : ℝ → ℝ) (a b x : ℝ) : ℝ := g a + (x - a) / (b - a) * (g b - g a)

/-- `g` is continuous on `[a, b]` and its second derivative inside is at most `M` in size. -/
def CurvatureLE (g : ℝ → ℝ) (M a b : ℝ) : Prop :=
  ContinuousOn g (Icc a b) ∧ ∃ g' g'' : ℝ → ℝ, ∀ x ∈ Ioo a b,
    HasDerivAt g (g' x) x ∧ HasDerivAt g' (g'' x) x ∧ |g'' x| ≤ M

/-- One side of `chord_error_le`: adding `M x² / 2` to `g` makes it convex, so it lies below its
chord. -/
private theorem le_chord_add {g g' g'' : ℝ → ℝ} {M a b x : ℝ} (hab : a < b) (hx : x ∈ Icc a b)
    (hc : ContinuousOn g (Icc a b))
    (hd : ∀ y ∈ Ioo a b, HasDerivAt g (g' y) y ∧ HasDerivAt g' (g'' y) y ∧ -M ≤ g'' y) :
    g x ≤ chord g a b x + M / 2 * ((x - a) * (b - x)) := by
  have hconv : ConvexOn ℝ (Icc a b) fun y => g y + M / 2 * y ^ 2 := by
    refine convexOn_of_hasDerivWithinAt2_nonneg (f' := fun y => g' y + M * y)
      (f'' := fun y => g'' y + M) (convex_Icc a b) (hc.add (by fun_prop)) ?_ ?_ ?_
    all_goals intro y hy; rw [interior_Icc] at hy; obtain ⟨h1, h2, h3⟩ := hd y hy
    · have h := h1.add (((hasDerivAt_id y).pow 2).const_mul (M / 2))
      exact (h.congr_deriv (by simp; ring)).hasDerivWithinAt
    · have h := h2.add ((hasDerivAt_id y).const_mul M)
      exact (h.congr_deriv (by simp)).hasDerivWithinAt
    · linarith
  have hne : b - a ≠ 0 := (sub_pos.mpr hab).ne'
  have h := hconv.2 (left_mem_Icc.mpr hab.le) (right_mem_Icc.mpr hab.le)
    (div_nonneg (sub_nonneg.mpr hx.2) (sub_pos.mpr hab).le)
    (div_nonneg (sub_nonneg.mpr hx.1) (sub_pos.mpr hab).le) (by field_simp; ring)
  simp only [smul_eq_mul] at h
  rw [show (b - x) / (b - a) * a + (x - a) / (b - a) * b = x by field_simp; ring] at h
  have e : (b - x) / (b - a) * (g a + M / 2 * a ^ 2) + (x - a) / (b - a) * (g b + M / 2 * b ^ 2) =
      chord g a b x + M / 2 * ((x - a) * (b - x)) + M / 2 * x ^ 2 := by
    unfold chord; field_simp; ring
  linarith

/-- **One axis.** The error at `x` is at most `M / 2` times the distances to the two grid points. -/
theorem chord_error_le {g : ℝ → ℝ} {M a b x : ℝ} (hab : a < b) (hx : x ∈ Icc a b)
    (hg : CurvatureLE g M a b) : |g x - chord g a b x| ≤ M / 2 * ((x - a) * (b - x)) := by
  obtain ⟨hc, g', g'', hd⟩ := hg
  have h1 := le_chord_add (M := M) hab hx hc fun y hy =>
    ⟨(hd y hy).1, (hd y hy).2.1, (abs_le.mp (hd y hy).2.2).1⟩
  have h2 := le_chord_add (g := fun y => -g y) (g' := fun y => -g' y) (g'' := fun y => -g'' y)
    (M := M) hab hx hc.neg fun y hy =>
    ⟨(hd y hy).1.neg, (hd y hy).2.1.neg, neg_le_neg (abs_le.mp (hd y hy).2.2).2⟩
  have e : chord (fun y => -g y) a b x = -chord g a b x := by unfold chord; ring
  rw [e] at h2
  exact abs_le.mpr ⟨by linarith, by linarith⟩

/-- **One axis, whole cell.** The error is at most `M h² / 8` for a cell of width `h`. -/
theorem chord_error_le_sq {g : ℝ → ℝ} {M a b x : ℝ} (hab : a < b) (hx : x ∈ Icc a b)
    (hg : CurvatureLE g M a b) : |g x - chord g a b x| ≤ M * (b - a) ^ 2 / 8 := by
  have hM : 0 ≤ M := by
    obtain ⟨-, g', g'', hd⟩ := hg
    exact (abs_nonneg _).trans (hd ((a + b) / 2) ⟨by linarith, by linarith⟩).2.2
  refine (chord_error_le hab hx hg).trans ?_
  nlinarith [mul_nonneg hM (sq_nonneg (x - a - (b - x)))]

/-- The gas-table value that `Gas::node` and `Gas::at` compute in the cell
`[F₀, F₁] × [P₀, P₁] × [T₀, T₁]` of a table that samples `f`. -/
noncomputable def tableValue (f : ℝ → ℝ → ℝ → ℝ) (F₀ F₁ P₀ P₁ T₀ T₁ far p t : ℝ) : ℝ :=
  lerp (fun k => if k = 0 then T₀ else T₁)
    (node (fun i j k => f (cond i F₁ F₀) (cond j P₁ P₀) (if k = 0 then T₀ else T₁))
      ((far - F₀) / (F₁ - F₀)) ((p - P₀) / (P₁ - P₀))) 0 t

private theorem abs_blend_le {w u v E : ℝ} (h0 : 0 ≤ w) (h1 : w ≤ 1) (hu : |u| ≤ E) (hv : |v| ≤ E) :
    |(1 - w) * u + w * v| ≤ E := by
  obtain ⟨a, b⟩ := abs_le.mp hu
  obtain ⟨c, d⟩ := abs_le.mp hv
  have := sub_nonneg.mpr h1
  exact abs_le.mpr ⟨by nlinarith, by nlinarith⟩

/-- **Three axes.** The error of the lookup is at most the sum of the errors along each axis. Only
the lines through the point and the cell's corners matter. -/
theorem table_error_le {f : ℝ → ℝ → ℝ → ℝ} {F₀ F₁ P₀ P₁ T₀ T₁ far p t EF EP ET : ℝ}
    (hF : F₀ < F₁) (hP : P₀ < P₁) (hfar : far ∈ Icc F₀ F₁) (hp : p ∈ Icc P₀ P₁)
    (eF : |f far p t - chord (fun u => f u p t) F₀ F₁ far| ≤ EF)
    (eP : ∀ u ∈ ({F₀, F₁} : Set ℝ), |f u p t - chord (fun q => f u q t) P₀ P₁ p| ≤ EP)
    (eT : ∀ u ∈ ({F₀, F₁} : Set ℝ), ∀ q ∈ ({P₀, P₁} : Set ℝ),
      |f u q t - chord (fun s => f u q s) T₀ T₁ t| ≤ ET) :
    |f far p t - tableValue f F₀ F₁ P₀ P₁ T₀ T₁ far p t| ≤ EF + EP + ET := by
  have wa : 0 ≤ (far - F₀) / (F₁ - F₀) ∧ (far - F₀) / (F₁ - F₀) ≤ 1 :=
    ⟨div_nonneg (sub_nonneg.mpr hfar.1) (sub_pos.mpr hF).le,
      (div_le_one (sub_pos.mpr hF)).mpr (by linarith [hfar.2])⟩
  have wb : 0 ≤ (p - P₀) / (P₁ - P₀) ∧ (p - P₀) / (P₁ - P₀) ≤ 1 :=
    ⟨div_nonneg (sub_nonneg.mpr hp.1) (sub_pos.mpr hP).le,
      (div_le_one (sub_pos.mpr hP)).mpr (by linarith [hp.2])⟩
  have hPs := abs_blend_le wa.1 wa.2 (eP F₀ (by simp)) (eP F₁ (by simp))
  have hTs := abs_blend_le wa.1 wa.2
    (abs_blend_le wb.1 wb.2 (eT F₀ (by simp) P₀ (by simp)) (eT F₀ (by simp) P₁ (by simp)))
    (abs_blend_le wb.1 wb.2 (eT F₁ (by simp) P₀ (by simp)) (eT F₁ (by simp) P₁ (by simp)))
  have h := (abs_add_three _ _ _).trans (add_le_add (add_le_add eF hPs) hTs)
  refine le_of_eq_of_le (congrArg _ ?_) h
  simp only [tableValue, lerp, node, chord, Bool.cond_true, Bool.cond_false]
  norm_num
  ring

/-- **Main result.** If the second derivatives of `f` along FAR, pressure and temperature are at most
`MF`, `MP` and `MT` in one cell, the lookup is off by at most
`(MF hF² + MP hP² + MT hT²) / 8` everywhere in it. -/
theorem table_error_le_sq {f : ℝ → ℝ → ℝ → ℝ} {F₀ F₁ P₀ P₁ T₀ T₁ far p t MF MP MT : ℝ}
    (hF : F₀ < F₁) (hP : P₀ < P₁) (hT : T₀ < T₁)
    (hfar : far ∈ Icc F₀ F₁) (hp : p ∈ Icc P₀ P₁) (ht : t ∈ Icc T₀ T₁)
    (cF : ∀ q ∈ Icc P₀ P₁, ∀ s ∈ Icc T₀ T₁, CurvatureLE (fun u => f u q s) MF F₀ F₁)
    (cP : ∀ u ∈ Icc F₀ F₁, ∀ s ∈ Icc T₀ T₁, CurvatureLE (fun q => f u q s) MP P₀ P₁)
    (cT : ∀ u ∈ Icc F₀ F₁, ∀ q ∈ Icc P₀ P₁, CurvatureLE (fun s => f u q s) MT T₀ T₁) :
    |f far p t - tableValue f F₀ F₁ P₀ P₁ T₀ T₁ far p t| ≤
      (MF * (F₁ - F₀) ^ 2 + MP * (P₁ - P₀) ^ 2 + MT * (T₁ - T₀) ^ 2) / 8 := by
  have corner {a b u : ℝ} (hab : a < b) (hu : u ∈ ({a, b} : Set ℝ)) : u ∈ Icc a b := by
    rcases hu with rfl | rfl
    exacts [left_mem_Icc.mpr hab.le, right_mem_Icc.mpr hab.le]
  have eF := chord_error_le_sq hF hfar (cF p hp t ht)
  have eP : ∀ u ∈ ({F₀, F₁} : Set ℝ), _ := fun u hu =>
    chord_error_le_sq hP hp (cP u (corner hF hu) t ht)
  have eT : ∀ u ∈ ({F₀, F₁} : Set ℝ), ∀ q ∈ ({P₀, P₁} : Set ℝ), _ := fun u hu q hq =>
    chord_error_le_sq hT ht (cT u (corner hF hu) q (corner hP hq))
  exact (table_error_le hF hP hfar hp eF eP eT).trans_eq (by ring)

/-- **Pressure term of ideal-gas entropy.** For `-R ln P` the error is at most
`R (ΔP / P₀)² / 8`, with `P₀` the lower pressure of the cell. -/
theorem log_pressure_error_le {R P₀ P₁ p : ℝ} (hR : 0 ≤ R) (h0 : 0 < P₀) (hP : P₀ < P₁)
    (hp : p ∈ Icc P₀ P₁) :
    |-R * Real.log p - chord (fun q => -R * Real.log q) P₀ P₁ p| ≤ R * ((P₁ - P₀) / P₀) ^ 2 / 8 := by
  have hc : CurvatureLE (fun q => -R * Real.log q) (R / P₀ ^ 2) P₀ P₁ := by
    refine ⟨continuousOn_const.mul (Real.continuousOn_log.mono fun q hq => ?_),
      fun q => -R * q⁻¹, fun q => R * (q ^ 2)⁻¹, fun q hq => ?_⟩
    · exact (h0.trans_le hq.1).ne'
    · have hq0 : 0 < q := h0.trans hq.1
      refine ⟨(Real.hasDerivAt_log hq0.ne').const_mul _,
        ((hasDerivAt_inv hq0.ne').const_mul _).congr_deriv (by ring), ?_⟩
      rw [abs_of_nonneg (by positivity)]
      change R * (q ^ 2)⁻¹ ≤ _
      rw [← div_eq_mul_inv]
      gcongr
      exact hq.1.le
  refine (chord_error_le_sq hP hp hc).trans_eq ?_
  field_simp

end CycleProofs
