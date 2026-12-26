import Mathlib.Analysis.Calculus.Deriv.Add
import Mathlib.Analysis.Calculus.Deriv.Mul
import Mathlib.Tactic.FieldSimp
import Mathlib.Tactic.Linarith
import Mathlib.Tactic.Ring

/-! # Gas-table lookup and its inverse (real-number model of `Gas::at` / `Gas::inv`)

A property is piecewise linear in temperature on a grid `x 0 < ... < x n`, with node values
blended bilinearly in FAR and pressure. -/

namespace CycleProofs

open Filter Topology

/-- `cell`: the binary search in `thermo.rs`. -/
noncomputable def cell (x : ℕ → ℝ) (v : ℝ) (lo hi : ℕ) : ℕ :=
  if hi - lo > 1 then
    if v < x ((lo + hi) / 2) then cell x v lo ((lo + hi) / 2) else cell x v ((lo + hi) / 2) hi
  else lo
termination_by hi - lo
decreasing_by all_goals omega

/-- Linear interpolation in cell `k`, as in `Gas::at`. -/
noncomputable def lerp (x y : ℕ → ℝ) (k : ℕ) (t : ℝ) : ℝ :=
  y k + (t - x k) / (x (k + 1) - x k) * (y (k + 1) - y k)

/-- `Gas::at`. Swapping `x` and `y` gives `Gas::inv`, which searches the blended node values. -/
noncomputable def lookup (x y : ℕ → ℝ) (n : ℕ) (t : ℝ) : ℝ := lerp x y (cell x t 0 n) t

/-- Strictly increasing on nodes `0..n`. -/
def Increasing (x : ℕ → ℝ) (n : ℕ) : Prop := ∀ k < n, x k < x (k + 1)

/-- The search returns a cell that contains the target; it needs no monotonicity. -/
theorem cell_spec (x : ℕ → ℝ) (v : ℝ) (lo hi : ℕ) (h : lo < hi) (h0 : x lo ≤ v) (h1 : v ≤ x hi) :
    lo ≤ cell x v lo hi ∧ cell x v lo hi < hi ∧ x (cell x v lo hi) ≤ v ∧
      v ≤ x (cell x v lo hi + 1) ∧
      (v < x (cell x v lo hi + 1) ∨ cell x v lo hi + 1 = hi) := by
  induction lo, hi using cell.induct x v with
  | case1 lo hi hgt hlt ih =>
    rw [cell, ite_eq_left hgt, ite_eq_left hlt]
    obtain ⟨a, b, c, d, e⟩ := ih (by omega) h0 hlt.le
    refine ⟨a, by omega, c, d, Or.inl ?_⟩
    rcases e with e | e
    · exact e
    · rw [e]; exact hlt
  | case2 lo hi hgt hlt ih =>
    rw [cell, ite_eq_left hgt, ite_eq_right hlt]
    obtain ⟨a, b, c, d, e⟩ := ih (by omega) (not_lt.mp hlt) h1
    exact ⟨by omega, b, c, d, e⟩
  | case3 lo hi hgt =>
    rw [cell, ite_eq_right hgt]
    have : hi = lo + 1 := by omega
    subst this
    exact ⟨le_rfl, h, h0, h1, Or.inr rfl⟩

theorem Increasing.le {x : ℕ → ℝ} {n : ℕ} (hx : Increasing x n) {i j : ℕ} (hij : i ≤ j)
    (hj : j ≤ n) : x i ≤ x j := by
  induction j, hij using Nat.le_induction with
  | base => exact le_rfl
  | succ j _ ih => exact (ih (by omega)).trans (hx j (by omega)).le

/-- Any cell containing `v` (half-open, closed for the last one) is the one the search finds. -/
theorem cell_unique {x : ℕ → ℝ} {n : ℕ} (hx : Increasing x n) {v : ℝ} {k : ℕ} (hk : k < n)
    (h0 : x k ≤ v) (h1 : v < x (k + 1) ∨ k + 1 = n ∧ v ≤ x n) : cell x v 0 n = k := by
  have hn : v ≤ x n := by
    rcases h1 with h | h
    · exact h.le.trans (hx.le (by omega) le_rfl)
    · exact h.2
  obtain ⟨-, b, c, d, e⟩ :=
    cell_spec x v 0 n (by omega) ((hx.le (Nat.zero_le k) hk.le).trans h0) hn
  apply le_antisymm
  · by_contra hc
    have h2 : x (k + 1) ≤ x (cell x v 0 n) := hx.le (by omega) b.le
    rcases h1 with h | h
    · linarith
    · omega
  · by_contra hc
    have h2 : x (cell x v 0 n + 1) ≤ x k := hx.le (by omega) hk.le
    rcases e with e | e
    · linarith
    · omega

theorem lerp_mem {x y : ℕ → ℝ} {k : ℕ} {t : ℝ} (hx : x k < x (k + 1)) (hy : y k < y (k + 1))
    (h0 : x k ≤ t) (h1 : t ≤ x (k + 1)) :
    y k ≤ lerp x y k t ∧ lerp x y k t ≤ y (k + 1) ∧ (t < x (k + 1) → lerp x y k t < y (k + 1)) := by
  have hd : 0 < x (k + 1) - x k := sub_pos.mpr hx
  have hy' : 0 < y (k + 1) - y k := sub_pos.mpr hy
  have a0 : 0 ≤ (t - x k) / (x (k + 1) - x k) := div_nonneg (by linarith) hd.le
  have a1 : (t - x k) / (x (k + 1) - x k) ≤ 1 := (div_le_one hd).mpr (by linarith)
  unfold lerp
  refine ⟨by nlinarith, by nlinarith, fun h => ?_⟩
  have : (t - x k) / (x (k + 1) - x k) < 1 := (div_lt_one hd).mpr (by linarith)
  nlinarith

theorem lerp_lerp {x y : ℕ → ℝ} {k : ℕ} (t : ℝ) (hx : x k < x (k + 1)) (hy : y k < y (k + 1)) :
    lerp y x k (lerp x y k t) = t := by
  have hd := (sub_pos.mpr hx).ne'
  have hy' := (sub_pos.mpr hy).ne'
  unfold lerp
  field_simp
  ring

/-- **Exactness.** Looking up and then inverting returns the starting value, everywhere on the
grid including nodes. With `x` and `y` swapped this is the other round trip. -/
theorem lookup_lookup {x y : ℕ → ℝ} {n : ℕ} (hn : 0 < n) (hx : Increasing x n)
    (hy : Increasing y n) {t : ℝ} (h0 : x 0 ≤ t) (h1 : t ≤ x n) :
    lookup y x n (lookup x y n t) = t := by
  obtain ⟨-, b, c, d, e⟩ := cell_spec x t 0 n hn h0 h1
  obtain ⟨p, q, r⟩ := lerp_mem (hx _ b) (hy _ b) c d
  have hc : cell y (lookup x y n t) 0 n = cell x t 0 n := by
    refine cell_unique hy b p ?_
    rcases e with e | e
    · exact Or.inl (r e)
    · exact Or.inr ⟨e, by rw [e] at q; exact q⟩
  rw [lookup, hc, lookup, lerp_lerp t (hx _ b) (hy _ b)]

theorem lookup_mem {x y : ℕ → ℝ} {n : ℕ} (hn : 0 < n) (hx : Increasing x n)
    (hy : Increasing y n) {t : ℝ} (h0 : x 0 ≤ t) (h1 : t ≤ x n) :
    y 0 ≤ lookup x y n t ∧ lookup x y n t ≤ y n := by
  obtain ⟨-, b, c, d, -⟩ := cell_spec x t 0 n hn h0 h1
  obtain ⟨p, q, -⟩ := lerp_mem (hx _ b) (hy _ b) c d
  exact ⟨(hy.le (Nat.zero_le _) b.le).trans p, q.trans (hy.le b le_rfl)⟩

/-- **Existence and uniqueness.** Each value in the range check of `Gas::inv` is attained at
exactly one temperature in the table, and `Gas::inv` returns it. -/
theorem existsUnique_temperature {x y : ℕ → ℝ} {n : ℕ} (hn : 0 < n) (hx : Increasing x n)
    (hy : Increasing y n) {v : ℝ} (h0 : y 0 ≤ v) (h1 : v ≤ y n) :
    ∃! t, (x 0 ≤ t ∧ t ≤ x n) ∧ lookup x y n t = v := by
  refine ⟨lookup y x n v, ⟨lookup_mem hn hy hx h0 h1, lookup_lookup hn hy hx h0 h1⟩, ?_⟩
  rintro t ⟨⟨a, b⟩, rfl⟩
  exact (lookup_lookup hn hx hy a b).symm

/-- Off the knots the lookup has the slope of its cell. -/
theorem hasDerivAt_lookup {x y : ℕ → ℝ} {n : ℕ} (hx : Increasing x n) {t : ℝ} {k : ℕ} (hk : k < n)
    (h0 : x k < t) (h1 : t < x (k + 1)) :
    HasDerivAt (lookup x y n) ((y (k + 1) - y k) / (x (k + 1) - x k)) t := by
  have hl : HasDerivAt (lerp x y k) ((y (k + 1) - y k) / (x (k + 1) - x k)) t := by
    have := ((((hasDerivAt_id t).sub_const (x k)).div_const (x (k + 1) - x k)).mul_const
      (y (k + 1) - y k)).const_add (y k)
    exact this.congr_deriv (by ring)
  refine hl.congr_of_eventuallyEq ?_
  filter_upwards [Ioo_mem_nhds h0 h1] with s hs
  rw [lookup, cell_unique hx hk hs.1.le (Or.inl hs.2)]

/-! ## FAR and pressure blending -/

/-- `Gas::node`: `c i j k` is the table at FAR row `i`, pressure row `j`, temperature `k`.
`a` may exceed one, which extrapolates in FAR. -/
def node (c : Bool → Bool → ℕ → ℝ) (a b : ℝ) (k : ℕ) : ℝ :=
  (1 - a - (b - a * b)) * c false false k + (b - a * b) * c false true k +
    (a - a * b) * c true false k + a * b * c true true k

/-- What the table loader checks for one FAR cell: each corner increases with temperature, and
so does the FAR-extrapolated curve at the limit weight `w`, at both pressures. -/
def LoaderCheck (c : Bool → Bool → ℕ → ℝ) (w : ℝ) (n : ℕ) : Prop :=
  (∀ i j, Increasing (c i j) n) ∧
    ∀ j, Increasing (fun k => (1 - w) * c false j k + w * c true j k) n

/-- **The loader check is sufficient and necessary** for every blend up to the FAR limit. -/
theorem loaderCheck_iff (c : Bool → Bool → ℕ → ℝ) {w : ℝ} (hw : 1 ≤ w) (n : ℕ) :
    LoaderCheck c w n ↔
      ∀ a b, 0 ≤ a → a ≤ w → 0 ≤ b → b ≤ 1 → Increasing (node c a b) n := by
  constructor
  · rintro ⟨hc, hlim⟩ a b ha haw hb hb1 k hk
    -- at each pressure the increment is positive for all `a` in `[0, w]`
    have key : ∀ j, 0 < (1 - a) * (c false j (k + 1) - c false j k) +
        a * (c true j (k + 1) - c true j k) := by
      intro j
      have h0 := sub_pos.mpr (hc false j k hk)
      have h2 := hlim j k hk
      simp only at h2
      have hw0 : 0 < w := by linarith
      have : 0 < w * ((1 - a) * (c false j (k + 1) - c false j k) +
          a * (c true j (k + 1) - c true j k)) := by
        rcases ha.eq_or_lt with rfl | ha'
        · nlinarith
        · have e1 : 0 ≤ (w - a) * (c false j (k + 1) - c false j k) :=
            mul_nonneg (by linarith) h0.le
          have e2 : 0 < a * ((1 - w) * (c false j (k + 1) - c false j k) +
              w * (c true j (k + 1) - c true j k)) := mul_pos ha' (by linarith)
          nlinarith
      exact pos_of_mul_pos_right this hw0.le
    have hf := key false
    have ht := key true
    have : 0 < node c a b (k + 1) - node c a b k := by
      have e : node c a b (k + 1) - node c a b k =
          (1 - b) * ((1 - a) * (c false false (k + 1) - c false false k) +
            a * (c true false (k + 1) - c true false k)) +
          b * ((1 - a) * (c false true (k + 1) - c false true k) +
            a * (c true true (k + 1) - c true true k)) := by
        unfold node; ring
      rw [e]
      rcases hb.eq_or_lt with rfl | hb'
      · linarith
      · have := mul_nonneg (sub_nonneg.mpr hb1) hf.le
        have := mul_pos hb' ht
        linarith
    linarith
  · intro h
    refine ⟨fun i j k hk => ?_, fun j k hk => ?_⟩
    · cases i <;> cases j
      · simpa [node] using h 0 0 le_rfl (by linarith) le_rfl zero_le_one k hk
      · simpa [node] using h 0 1 le_rfl (by linarith) zero_le_one le_rfl k hk
      · simpa [node] using h 1 0 zero_le_one hw le_rfl zero_le_one k hk
      · simpa [node] using h 1 1 zero_le_one hw zero_le_one le_rfl k hk
    · cases j
      · simpa [node] using h w 0 (by linarith) le_rfl le_rfl zero_le_one k hk
      · simpa [node] using h w 1 (by linarith) le_rfl zero_le_one le_rfl k hk

/-- **Main result.** On a table the loader accepts, for any FAR up to the extrapolation limit
and any pressure in the table, each in-range `h` or `S` has exactly one temperature. -/
theorem temperature_inversion {x : ℕ → ℝ} {c : Bool → Bool → ℕ → ℝ} {w a b v : ℝ} {n : ℕ}
    (hn : 0 < n) (hx : Increasing x n) (hw : 1 ≤ w) (hc : LoaderCheck c w n)
    (ha : 0 ≤ a) (haw : a ≤ w) (hb : 0 ≤ b) (hb1 : b ≤ 1)
    (h0 : node c a b 0 ≤ v) (h1 : v ≤ node c a b n) :
    ∃! t, (x 0 ≤ t ∧ t ≤ x n) ∧ lookup x (node c a b) n t = v :=
  existsUnique_temperature hn hx ((loaderCheck_iff c hw n).mp hc a b ha haw hb hb1) h0 h1

end CycleProofs
