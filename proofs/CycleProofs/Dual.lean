import CycleProofs.Inversion
import Mathlib.Analysis.SpecialFunctions.Pow.Deriv
import Mathlib.Analysis.SpecialFunctions.Sqrt

/-! # Forward-mode dual numbers (real-number model of `Dual<N>` and the scalar tape operations)

One derivative seed; `Dual<N>` applies the same rule to each of its `N` seeds. -/

namespace CycleProofs

open Filter Topology

structure Dual where
  v : ℝ
  d : ℝ

namespace Dual
noncomputable section

/-- `Dual::chain`. -/
def chain (a : Dual) (f df : ℝ) : Dual := ⟨f, a.d * df⟩
def add (a b : Dual) : Dual := ⟨a.v + b.v, a.d + b.d⟩
def sub (a b : Dual) : Dual := ⟨a.v - b.v, a.d - b.d⟩
def mul (a b : Dual) : Dual := ⟨a.v * b.v, a.d * b.v + a.v * b.d⟩
/-- As coded: `q = 1/b`, `v = a q`, `d = (a' - v b') q`. -/
def div (a b : Dual) : Dual := ⟨a.v * (1 / b.v), (a.d - a.v * (1 / b.v) * b.d) * (1 / b.v)⟩
def pow (a b : Dual) : Dual :=
  (a.chain (a.v ^ b.v) (b.v * a.v ^ b.v / a.v)).add (b.chain 0 (a.v ^ b.v * Real.log a.v))
def sqrt (a : Dual) : Dual := a.chain (Real.sqrt a.v) (0.5 / Real.sqrt a.v)
def exp (a : Dual) : Dual := a.chain (Real.exp a.v) (Real.exp a.v)
def log (a : Dual) : Dual := a.chain (Real.log a.v) (1 / a.v)
def max (a b : Dual) : Dual := if a.v > b.v then a else b
/-- `Kind::Table`. -/
def table (x y : ℕ → ℝ) (n : ℕ) (a : Dual) : Dual :=
  let k := cell x a.v 0 n
  let s := (y (k + 1) - y k) / (x (k + 1) - x k)
  a.chain (y k + s * (a.v - x k)) s

end
end Dual

/-- Straight-line programs over the scalar tape operations. -/
inductive Expr (ι : Type)
  | var (i : ι)
  | const (c : ℝ)
  | add (a b : Expr ι)
  | sub (a b : Expr ι)
  | mul (a b : Expr ι)
  | div (a b : Expr ι)
  | pow (a b : Expr ι)
  | sqrt (a : Expr ι)
  | exp (a : Expr ι)
  | log (a : Expr ι)
  | max (a b : Expr ι)
  | table (x y : ℕ → ℝ) (n : ℕ) (a : Expr ι)

namespace Expr
noncomputable section
variable {ι : Type}

/-- The mathematical function. -/
def eval (u : ι → ℝ) : Expr ι → ℝ
  | var i => u i
  | const c => c
  | add a b => a.eval u + b.eval u
  | sub a b => a.eval u - b.eval u
  | mul a b => a.eval u * b.eval u
  | div a b => a.eval u / b.eval u
  | pow a b => a.eval u ^ b.eval u
  | sqrt a => Real.sqrt (a.eval u)
  | exp a => Real.exp (a.eval u)
  | log a => Real.log (a.eval u)
  | max a b => Max.max (a.eval u) (b.eval u)
  | table x y n a => lookup x y n (a.eval u)

/-- What the solver computes. -/
def dual (u : ι → Dual) : Expr ι → Dual
  | var i => u i
  | const c => ⟨c, 0⟩
  | add a b => (a.dual u).add (b.dual u)
  | sub a b => (a.dual u).sub (b.dual u)
  | mul a b => (a.dual u).mul (b.dual u)
  | div a b => (a.dual u).div (b.dual u)
  | pow a b => (a.dual u).pow (b.dual u)
  | sqrt a => (a.dual u).sqrt
  | exp a => (a.dual u).exp
  | log a => (a.dual u).log
  | max a b => (a.dual u).max (b.dual u)
  | table x y n a => (a.dual u).table x y n

/-- No operation sits on a kink, a knot, or the edge of its domain. -/
def Smooth (u : ι → ℝ) : Expr ι → Prop
  | var _ | const _ => True
  | add a b | sub a b | mul a b => a.Smooth u ∧ b.Smooth u
  | div a b => a.Smooth u ∧ b.Smooth u ∧ b.eval u ≠ 0
  | pow a b => a.Smooth u ∧ b.Smooth u ∧ 0 < a.eval u
  | sqrt a | log a => a.Smooth u ∧ 0 < a.eval u
  | exp a => a.Smooth u
  | max a b => a.Smooth u ∧ b.Smooth u ∧ a.eval u ≠ b.eval u
  | table x _ n a => a.Smooth u ∧ Increasing x n ∧ ∃ k < n, x k < a.eval u ∧ a.eval u < x (k + 1)

/-- The value part is the function value, with no smoothness needed. -/
theorem dual_v (u : ι → Dual) (e : Expr ι) : (e.dual u).v = e.eval fun i => (u i).v := by
  induction e with
  | var i => rfl
  | const c => rfl
  | add a b ha hb => simp [dual, eval, Dual.add, ha, hb]
  | sub a b ha hb => simp [dual, eval, Dual.sub, ha, hb]
  | mul a b ha hb => simp [dual, eval, Dual.mul, ha, hb]
  | div a b ha hb => simp [dual, eval, Dual.div, ha, hb, div_eq_mul_inv]
  | pow a b ha hb => simp [dual, eval, Dual.pow, Dual.add, Dual.chain, ha, hb]
  | sqrt a ha => simp [dual, eval, Dual.sqrt, Dual.chain, ha]
  | exp a ha => simp [dual, eval, Dual.exp, Dual.chain, ha]
  | log a ha => simp [dual, eval, Dual.log, Dual.chain, ha]
  | max a b ha hb =>
    simp only [dual, eval, Dual.max, ← ha, ← hb]
    split_ifs with h
    · exact (max_eq_left h.le).symm
    · exact (max_eq_right (not_lt.mp h)).symm
  | table x y n a ha =>
    simp only [dual, eval, Dual.table, Dual.chain, ← ha, lookup, lerp]
    ring

/-- **Main result.** Along any differentiable path of inputs, the derivative part of the dual
evaluation is the exact derivative of the program. -/
theorem hasDerivAt_dual {u : ℝ → ι → ℝ} {du : ι → ℝ} {s : ℝ}
    (hu : ∀ i, HasDerivAt (fun r => u r i) (du i) s) (e : Expr ι) (he : e.Smooth (u s)) :
    HasDerivAt (fun r => e.eval (u r)) (e.dual fun i => ⟨u s i, du i⟩).d s := by
  have val : ∀ e : Expr ι, (e.dual fun i => ⟨u s i, du i⟩).v = e.eval (u s) :=
    fun e => dual_v _ e
  induction e with
  | var i => exact hu i
  | const c => exact hasDerivAt_const s c
  | add a b ha hb => exact (ha he.1).add (hb he.2)
  | sub a b ha hb => exact (ha he.1).sub (hb he.2)
  | mul a b ha hb =>
    refine ((ha he.1).mul (hb he.2)).congr_deriv ?_
    simp only [dual, Dual.mul, val]
  | div a b ha hb =>
    have h0 := he.2.2
    refine ((ha he.1).div (hb he.2.1) h0).congr_deriv ?_
    simp only [dual, Dual.div, val]
    field_simp
  | pow a b ha hb =>
    have h0 := he.2.2
    refine ((ha he.1).rpow (hb he.2.1) h0).congr_deriv ?_
    simp only [dual, Dual.pow, Dual.add, Dual.chain, val]
    rw [Real.rpow_sub_one h0.ne']
    ring
  | sqrt a ha =>
    refine ((ha he.1).sqrt he.2.ne').congr_deriv ?_
    simp only [dual, Dual.sqrt, Dual.chain, val]
    have := (Real.sqrt_pos.mpr he.2).ne'
    field_simp
    ring
  | exp a ha =>
    refine (ha he).exp.congr_deriv ?_
    simp only [dual, Dual.exp, Dual.chain, val]
    ring
  | log a ha =>
    refine ((ha he.1).log he.2.ne').congr_deriv ?_
    simp only [dual, Dual.log, Dual.chain, val]
    ring
  | max a b ha hb =>
    have ca := (ha he.1).continuousAt
    have cb := (hb he.2.1).continuousAt
    simp only [dual, Dual.max, val, eval]
    split_ifs with h
    · refine (ha he.1).congr_of_eventuallyEq ?_
      filter_upwards [cb.eventually_lt ca h] with r hr using max_eq_left hr.le
    · refine (hb he.2.1).congr_of_eventuallyEq ?_
      have h' := lt_of_le_of_ne (not_lt.mp h) he.2.2
      filter_upwards [ca.eventually_lt cb h'] with r hr using max_eq_right hr.le
  | table x y n a ha =>
    obtain ⟨h, hx, k, hk, h0, h1⟩ := he
    refine ((hasDerivAt_lookup (y := y) hx hk h0 h1).comp s (ha h)).congr_deriv ?_
    simp only [dual, Dual.table, Dual.chain, val, cell_unique hx hk h0.le (Or.inl h1)]
    ring

end
end Expr
end CycleProofs
