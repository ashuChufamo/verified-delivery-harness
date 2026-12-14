"""Z3 SMT invariant verification for financial and policy rules."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import z3


@dataclass(frozen=True)
class Z3ProofResult:
    property_name: str
    proved: bool
    counterexample: str | None = None


def verify_refund_cap_cents(
    cap_expr_builder: Callable[[z3.ArithRef, z3.ArithRef, z3.ArithRef], z3.ArithRef] | None = None,
) -> Z3ProofResult:
    """Prove that capped refund cents is always in [0, paid_cents - already_refunded_cents]."""
    paid = z3.Int("paid_cents")
    already = z3.Int("already_refunded_cents")
    requested = z3.Int("requested_cents")

    remaining = z3.If(paid - already > 0, paid - already, 0)
    if cap_expr_builder is None:
        # Default safe formula: min(max(requested, 0), remaining)
        capped = z3.If(
            requested <= 0,
            0,
            z3.If(requested <= remaining, requested, remaining),
        )
    else:
        capped = cap_expr_builder(paid, already, requested)

    solver = z3.Solver()
    solver.add(paid >= 0, already >= 0, already <= paid)
    # Negation of safety property: capped < 0 OR capped > (paid - already)
    solver.add(z3.Or(capped < 0, capped > paid - already))

    if solver.check() == z3.unsat:
        return Z3ProofResult("refund_cap_cents", proved=True)
    return Z3ProofResult(
        "refund_cap_cents",
        proved=False,
        counterexample=str(solver.model()),
    )


def verify_approval_threshold_cents(
    requires_approval_builder: Callable[[z3.ArithRef, z3.ArithRef], z3.BoolRef] | None = None,
) -> Z3ProofResult:
    """Prove: amount > limit => requires_approval, and amount == limit => NOT requires_approval."""
    amount = z3.Int("amount_cents")
    limit = z3.Int("limit_cents")

    if requires_approval_builder is None:
        req = amount > limit
    else:
        req = requires_approval_builder(amount, limit)

    solver = z3.Solver()
    solver.add(amount >= 0, limit >= 0)
    violation = z3.Or(
        z3.And(amount > limit, z3.Not(req)),
        z3.And(amount == limit, req),
    )
    solver.add(violation)

    if solver.check() == z3.unsat:
        return Z3ProofResult("approval_threshold_cents", proved=True)
    return Z3ProofResult(
        "approval_threshold_cents",
        proved=False,
        counterexample=str(solver.model()),
    )


def verify_kit_proration_bound() -> Z3ProofResult:
    """Prove integer-cent kit proration never exceeds kit_paid_cents when part_list <= sum_list."""
    kit_paid = z3.Int("kit_paid_cents")
    part_list = z3.Int("part_list_cents")
    sum_list = z3.Int("sum_list_cents")

    # Round half-down / floor division bound check: (kit_paid * part_list) // sum_list <= kit_paid
    prorated = (kit_paid * part_list) / sum_list
    solver = z3.Solver()
    solver.add(kit_paid >= 0, part_list > 0, sum_list >= part_list)
    solver.add(z3.Or(prorated < 0, prorated > kit_paid))

    if solver.check() == z3.unsat:
        return Z3ProofResult("kit_proration_bound", proved=True)
    return Z3ProofResult(
        "kit_proration_bound",
        proved=False,
        counterexample=str(solver.model()),
    )


def run_all_money_invariants() -> list[Z3ProofResult]:
    return [
        verify_refund_cap_cents(),
        verify_approval_threshold_cents(),
        verify_kit_proration_bound(),
    ]
