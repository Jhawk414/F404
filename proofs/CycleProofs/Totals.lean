import Mathlib.Analysis.Calculus.Deriv.Add
import Mathlib.Analysis.Calculus.Deriv.Comp
import Mathlib.Analysis.Calculus.Deriv.Mul
import Mathlib.Analysis.Calculus.ImplicitFunction.ProdDomain
import Mathlib.Tactic.FieldSimp
import Mathlib.Tactic.Linarith

/-! # Total derivatives of a converged solve (model of `eval_at` and `through_design`)

`U` are the inputs, `X` the unknowns, `R : U × X → X` the residual. Derivatives are the full
Fréchet derivatives, so `R' ∘L inl` is `R_u` and `R' ∘L inr` is `R_x`. -/

namespace CycleProofs

open Filter Topology ContinuousLinearMap

variable {U X Y S Z : Type*}
  [NormedAddCommGroup U] [NormedSpace ℝ U] [CompleteSpace U]
  [NormedAddCommGroup X] [NormedSpace ℝ X] [CompleteSpace X]
  [NormedAddCommGroup Y] [NormedSpace ℝ Y]
  [NormedAddCommGroup S] [NormedSpace ℝ S] [CompleteSpace S]
  [NormedAddCommGroup Z] [NormedSpace ℝ Z] [CompleteSpace Z]

/-- `dx/du = -R_x⁻¹ R_u`. -/
noncomputable def solveDeriv (R' : U × X →L[ℝ] X) : U →L[ℝ] X :=
  -(R' ∘L inr ℝ U X).inverse ∘L (R' ∘L inl ℝ U X)

/-- `dy/du = y_u - y_x R_x⁻¹ R_u`. -/
noncomputable def total (y' : U × X →L[ℝ] Y) (R' : U × X →L[ℝ] X) : U →L[ℝ] Y :=
  y' ∘L inl ℝ U X + (y' ∘L inr ℝ U X) ∘L solveDeriv R'

/-- Near a root with nonsingular `R_x` there is a solution branch. -/
theorem exists_solution {R : U × X → X} {R' : U × X →L[ℝ] X} {u₀ : U} {x₀ : X}
    (hR : HasStrictFDerivAt R R' (u₀, x₀)) (hinv : (R' ∘L inr ℝ U X).IsInvertible)
    (h0 : R (u₀, x₀) = 0) :
    ∃ x : U → X, x u₀ = x₀ ∧ ContinuousAt x u₀ ∧ ∀ᶠ u in 𝓝 u₀, R (u, x u) = 0 := by
  have hx : hR.implicitFunctionOfProdDomain hinv u₀ = x₀ :=
    (hR.eventually_apply_eq_iff_implicitFunctionOfProdDomain hinv).self_of_nhds.mp rfl
  refine ⟨hR.implicitFunctionOfProdDomain hinv, hx,
    (hR.hasStrictFDerivAt_implicitFunctionOfProdDomain hinv).continuousAt, ?_⟩
  simpa [h0] using hR.eventually_apply_implicitFunctionOfProdDomain hinv

/-- **Any** continuous branch of solutions has derivative `-R_x⁻¹ R_u`. -/
theorem hasFDerivAt_solution {R : U × X → X} {R' : U × X →L[ℝ] X} {u₀ : U} {x : U → X}
    (hR : HasStrictFDerivAt R R' (u₀, x u₀)) (hinv : (R' ∘L inr ℝ U X).IsInvertible)
    (hx : ContinuousAt x u₀) (hsol : ∀ᶠ u in 𝓝 u₀, R (u, x u) = 0) :
    HasFDerivAt x (solveDeriv R') u₀ := by
  refine (hR.hasStrictFDerivAt_implicitFunctionOfProdDomain hinv).hasFDerivAt.congr_of_eventuallyEq
    ?_
  have hpair : Tendsto (fun u => (u, x u)) (𝓝 u₀) (𝓝 (u₀, x u₀)) :=
    (continuousAt_id.prodMk hx).tendsto
  filter_upwards [hpair.eventually
    (hR.eventually_apply_eq_iff_implicitFunctionOfProdDomain hinv), hsol] with u hu h
  exact (hu.mp (h.trans hsol.self_of_nhds.symm)).symm

/-- **Totals.** Outputs of a converged solve have derivative `y_u - y_x R_x⁻¹ R_u`. -/
theorem hasFDerivAt_total {R : U × X → X} {R' : U × X →L[ℝ] X} {y : U × X → Y}
    {y' : U × X →L[ℝ] Y} {u₀ : U} {x : U → X}
    (hR : HasStrictFDerivAt R R' (u₀, x u₀)) (hinv : (R' ∘L inr ℝ U X).IsInvertible)
    (hx : ContinuousAt x u₀) (hsol : ∀ᶠ u in 𝓝 u₀, R (u, x u) = 0)
    (hy : HasFDerivAt y y' (u₀, x u₀)) :
    HasFDerivAt (fun u => y (u, x u)) (total y' R') u₀ := by
  have h := hy.comp u₀ ((hasFDerivAt_id u₀).prodMk (hasFDerivAt_solution hR hinv hx hsol))
  refine h.congr_fderiv ?_
  ext v
  have : (v, solveDeriv R' v) = inl ℝ U X v + inr ℝ U X (solveDeriv R' v) := by simp
  change y' (v, solveDeriv R' v) = y' (inl ℝ U X v) + y' (inr ℝ U X (solveDeriv R' v))
  rw [this, map_add]

/-- **DESIGN to off-design.** The off-design solve takes the inputs `u` and the sizes `s(u)`
found by the DESIGN solve. Its output derivative is the size block times the DESIGN total plus
the direct block, which is what `through_design` computes. -/
theorem hasFDerivAt_through_design
    -- DESIGN: unknowns `x`, sizes `s`
    {Rd : U × X → X} {Rd' : U × X →L[ℝ] X} {s : U × X → S} {s' : U × X →L[ℝ] S}
    {u₀ : U} {x : U → X}
    (hRd : HasStrictFDerivAt Rd Rd' (u₀, x u₀)) (hd : (Rd' ∘L inr ℝ U X).IsInvertible)
    (hx : ContinuousAt x u₀) (hxsol : ∀ᶠ u in 𝓝 u₀, Rd (u, x u) = 0)
    (hs : HasFDerivAt s s' (u₀, x u₀))
    -- off-design: inputs `(u, s)`, unknowns `z`, outputs `y`
    {Ro : (U × S) × Z → Z} {Ro' : (U × S) × Z →L[ℝ] Z} {y : (U × S) × Z → Y}
    {y' : (U × S) × Z →L[ℝ] Y} {z : U × S → Z}
    (hRo : HasStrictFDerivAt Ro Ro' ((u₀, s (u₀, x u₀)), z (u₀, s (u₀, x u₀))))
    (ho : (Ro' ∘L inr ℝ (U × S) Z).IsInvertible)
    (hz : ContinuousAt z (u₀, s (u₀, x u₀)))
    (hzsol : ∀ᶠ p in 𝓝 (u₀, s (u₀, x u₀)), Ro (p, z p) = 0)
    (hy : HasFDerivAt y y' ((u₀, s (u₀, x u₀)), z (u₀, s (u₀, x u₀)))) :
    HasFDerivAt (fun u => y ((u, s (u, x u)), z (u, s (u, x u))))
      ((total y' Ro' ∘L inr ℝ U S) ∘L total s' Rd' + total y' Ro' ∘L inl ℝ U S) u₀ := by
  have hdes := hasFDerivAt_total hRd hd hx hxsol hs
  have hod := hasFDerivAt_total hRo ho hz hzsol hy
  have h := HasFDerivAt.comp (f := fun u => (u, s (u, x u))) u₀ hod
    ((hasFDerivAt_id u₀).prodMk hdes)
  refine h.congr_fderiv ?_
  ext v
  have : (v, total s' Rd' v) = inr ℝ U S (total s' Rd' v) + inl ℝ U S v := by simp
  change total y' Ro' (v, total s' Rd' v) =
    total y' Ro' (inr ℝ U S (total s' Rd' v)) + total y' Ro' (inl ℝ U S v)
  rw [this, map_add]

/-- **Newton step for derivatives.** `static_state` and `flight` solve for a scalar root `p` in
plain numbers, then return `p - r / R_p` with `r` the residual evaluated on dual numbers at fixed
`p`. That step leaves the value unchanged and carries the root's exact derivative. -/
theorem hasDerivAt_root_newton {R : ℝ × ℝ → ℝ} {R' : ℝ × ℝ →L[ℝ] ℝ} {u₀ : ℝ} {p : ℝ → ℝ}
    (hR : HasStrictFDerivAt R R' (u₀, p u₀)) (hp : R' (0, 1) ≠ 0)
    (hc : ContinuousAt p u₀) (hsol : ∀ᶠ u in 𝓝 u₀, R (u, p u) = 0) :
    p u₀ - R (u₀, p u₀) / R' (0, 1) = p u₀ ∧
      HasDerivAt p (0 - R' (1, 0) / R' (0, 1)) u₀ ∧
      HasDerivAt (fun u => p u₀ - R (u, p u₀) / R' (0, 1)) (0 - R' (1, 0) / R' (0, 1)) u₀ := by
  have hinv : (R' ∘L inr ℝ ℝ ℝ).IsInvertible := by
    refine ⟨ContinuousLinearEquiv.unitsEquivAut ℝ (Units.mk0 _ hp), ?_⟩
    ext
    simp
  have hx := (hasFDerivAt_solution hR hinv hc hsol).hasDerivAt
  refine ⟨by rw [hsol.self_of_nhds]; simp, ?_, ?_⟩
  · refine hx.congr_deriv ?_
    -- `R_x` applied to the derivative is `-R_u`
    have h1 : R' (0, solveDeriv R' 1) = -R' (1, 0) := by
      have := hinv.self_apply_inverse (R' (1, 0))
      have e : ((0 : ℝ), solveDeriv R' 1) = -(0, (R' ∘L inr ℝ ℝ ℝ).inverse (R' (1, 0))) := by
        simp [solveDeriv]
      rw [e, map_neg]
      exact congrArg Neg.neg this
    have h2 : R' (0, solveDeriv R' 1) = solveDeriv R' 1 * R' (0, 1) := by
      have := R'.map_smul (solveDeriv R' 1) (0, 1)
      simpa using this
    field_simp
    linarith
  · have h1 : HasDerivAt (fun u => R (u, p u₀)) (R' (1, 0)) u₀ :=
      hR.hasFDerivAt.comp_hasDerivAt u₀ ((hasDerivAt_id u₀).prodMk (hasDerivAt_const u₀ (p u₀)))
    exact ((hasDerivAt_const u₀ (p u₀)).sub (h1.div_const _))

end CycleProofs
