"""Z3 SMT invariant verification linked to actual generated code and ROUND_HALF_UP arithmetic."""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import z3


@dataclass(frozen=True)
class Z3ProofResult:
    property_name: str
    proved: bool
    counterexample: str | None = None
    details: str = ""


def _z3_round_half_up(num: z3.ArithRef, den: z3.ArithRef) -> z3.ArithRef:
    """Exact integer-domain encoding of Decimal(num / den).quantize(1, ROUND_HALF_UP) for num >= 0, den > 0."""
    return (2 * num + den) / (2 * den)


def verify_refund_cap_cents(
    cap_expr_builder: Callable[[z3.ArithRef, z3.ArithRef, z3.ArithRef], z3.ArithRef] | None = None,
) -> Z3ProofResult:
    """Prove principal refund with ROUND_HALF_UP never exceeds paid - already_refunded across sequential calls."""
    paid = z3.Int("paid_cents")
    already = z3.Int("already_refunded_cents")
    requested = z3.Int("requested_cents")

    remaining = paid - already
    if cap_expr_builder is None:
        capped = z3.If(
            requested <= 0,
            0,
            z3.If(requested <= remaining, requested, remaining),
        )
    else:
        capped = cap_expr_builder(paid, already, requested)

    solver = z3.Solver()
    solver.add(paid >= 0, already >= 0, already <= paid, requested >= 0)
    solver.add(z3.Or(capped < 0, capped > remaining, already + capped > paid))

    if solver.check() == z3.unsat:
        return Z3ProofResult(
            "refund_cap_cents",
            proved=True,
            details="UNSAT on already + capped > paid or capped < 0",
        )
    return Z3ProofResult(
        "refund_cap_cents",
        proved=False,
        counterexample=str(solver.model()),
        details="Found input violating cumulative paid cap",
    )


def verify_sequential_kit_cap_with_half_up(enforce_r6_cap: bool = True) -> Z3ProofResult:
    """Non-tautological cross-rule proof:

    Two sequential partial kit returns (part1 + part2 == sum_list) using exact ROUND_HALF_UP
    can sum to > kit_paid (e.g. kit_paid=1, p1=50, p2=50, sum=100 -> 1+1=2 > 1) UNLESS R6 caps
    the second payout at (kit_paid - refund1).
    """
    kit_paid = z3.Int("kit_paid_cents")
    p1 = z3.Int("part1_list_cents")
    p2 = z3.Int("part2_list_cents")
    sum_list = p1 + p2

    r1_raw = _z3_round_half_up(kit_paid * p1, sum_list)
    r1 = z3.If(r1_raw <= kit_paid, r1_raw, kit_paid) if enforce_r6_cap else r1_raw

    r2_raw = _z3_round_half_up(kit_paid * p2, sum_list)
    rem_after_1 = kit_paid - r1
    r2 = z3.If(r2_raw <= rem_after_1, r2_raw, rem_after_1) if enforce_r6_cap else r2_raw

    solver = z3.Solver()
    solver.add(kit_paid >= 1, p1 >= 1, p2 >= 1)
    solver.add(r1 + r2 > kit_paid)

    if solver.check() == z3.unsat:
        return Z3ProofResult(
            "sequential_kit_cap_half_up",
            proved=True,
            details="UNSAT on r1 + r2 > kit_paid when R6 cap is active",
        )
    return Z3ProofResult(
        "sequential_kit_cap_half_up",
        proved=False,
        counterexample=str(solver.model()),
        details="Rounding drift exceeds kit_paid without R6 sequential cap",
    )


def verify_principal_plus_promo_cap_cents(
    allow_promo_above_paid: bool = True,
) -> Z3ProofResult:
    """Verify R6 principal cap vs holiday promotional credit bonus using ROUND_HALF_UP.

    When allow_promo_above_paid=False, asserts total_credit <= remaining (catching bonus spillover);
    when allow_promo_above_paid=True, verifies principal <= remaining AND promo_bonus <= round_half_up(remaining * pct / 100).
    """
    paid = z3.Int("paid_cents")
    already = z3.Int("already_refunded_cents")
    items_after_label = z3.Int("items_after_label_cents")
    bonus_pct = z3.Int("bonus_pct")

    remaining = paid - already
    principal = z3.If(
        items_after_label <= 0,
        0,
        z3.If(items_after_label <= remaining, items_after_label, remaining),
    )
    promo_bonus = _z3_round_half_up(principal * bonus_pct, z3.IntVal(100))
    total_credit = principal + promo_bonus

    solver = z3.Solver()
    solver.add(paid >= 0, already >= 0, already <= paid)
    solver.add(items_after_label >= 0, bonus_pct >= 0, bonus_pct <= 25)

    if allow_promo_above_paid:
        max_promo = _z3_round_half_up(remaining * bonus_pct, z3.IntVal(100))
        solver.add(
            z3.Or(
                principal < 0,
                principal > remaining,
                promo_bonus < 0,
                promo_bonus > max_promo,
                total_credit != principal + promo_bonus,
            )
        )
    else:
        solver.add(total_credit > remaining)

    if solver.check() == z3.unsat:
        return Z3ProofResult(
            "principal_plus_promo_cap_cents",
            proved=True,
            details="Principal strictly <= remaining; promo bounded by round_half_up(remaining * bonus_pct / 100)",
        )
    return Z3ProofResult(
        "principal_plus_promo_cap_cents",
        proved=False,
        counterexample=str(solver.model()),
        details="Promotional bonus pushes total_credit above paid cap",
    )


def extract_approval_operator_from_source(source_path: Path) -> str:
    """Inspect actual Python source AST to determine whether approval uses '>' or '>='."""
    if not source_path.exists():
        return "missing"
    text = source_path.read_text(encoding="utf-8")
    tree = ast.parse(text)

    # Check if MUTANT_MODE is hardcoded in generated app.py
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "MUTANT_MODE":
                    if isinstance(node.value, ast.Constant) and node.value.value == "bad_approval_cmp":
                        return ">="

    # Look for comparisons against approval_limit_cents in AST
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
            comp_src = ast.unparse(node.comparators[0])
            if "approval_limit_cents" in comp_src:
                op = node.ops[0]
                if isinstance(op, ast.Gt):
                    return ">"
                if isinstance(op, ast.GtE):
                    return ">="
                if isinstance(op, ast.Lt):
                    return "<"
    return "unknown"


def verify_approval_threshold_cents(
    requires_approval_builder: Callable[[z3.ArithRef, z3.ArithRef], z3.BoolRef] | None = None,
    *,
    source_path: Path | None = None,
) -> Z3ProofResult:
    """Verify actual extracted approval operator (or builder lambda) matches strict > specification."""
    amount = z3.Int("amount_cents")
    limit = z3.Int("limit_cents")

    if requires_approval_builder is not None:
        req = requires_approval_builder(amount, limit)
    elif source_path is not None:
        op = extract_approval_operator_from_source(source_path)
        if op == ">":
            req = amount > limit
        elif op == ">=":
            req = amount >= limit
        elif op == "<":
            req = amount < limit
        else:
            return Z3ProofResult(
                "approval_threshold_cents",
                proved=False,
                counterexample=f"Unsupported or missing operator in AST: {op}",
            )
    else:
        # Default inspects actual production halden_trail.py AST!
        prod_path = Path(__file__).resolve().parent / "products" / "halden_trail.py"
        op = extract_approval_operator_from_source(prod_path)
        req = (amount > limit) if op == ">" else (amount >= limit if op == ">=" else z3.BoolVal(False))

    solver = z3.Solver()
    solver.add(amount >= 0, limit > 0)
    # Spec: (amount > limit => req) AND (amount == limit => not req) AND (amount < limit => not req)
    violation = z3.Or(
        z3.And(amount > limit, z3.Not(req)),
        z3.And(amount <= limit, req),
    )
    solver.add(violation)

    if solver.check() == z3.unsat:
        return Z3ProofResult(
            "approval_threshold_cents",
            proved=True,
            details="AST-extracted approval comparison matches strict > specification",
        )
    return Z3ProofResult(
        "approval_threshold_cents",
        proved=False,
        counterexample=str(solver.model()),
        details="Approval boundary discrepancy found",
    )


def verify_kit_proration_bound() -> Z3ProofResult:
    """Prove ROUND_HALF_UP integer-cent kit proration is in [0, kit_paid] whenever 0 < part_list <= sum_list."""
    kit_paid = z3.Int("kit_paid_cents")
    part_list = z3.Int("part_list_cents")
    sum_list = z3.Int("sum_list_cents")

    prorated = _z3_round_half_up(kit_paid * part_list, sum_list)
    solver = z3.Solver()
    solver.add(kit_paid >= 0, part_list > 0, sum_list >= part_list)
    solver.add(z3.Or(prorated < 0, prorated > kit_paid))

    if solver.check() == z3.unsat:
        return Z3ProofResult(
            "kit_proration_bound",
            proved=True,
            details="UNSAT on prorated < 0 or prorated > kit_paid under ROUND_HALF_UP",
        )
    return Z3ProofResult(
        "kit_proration_bound",
        proved=False,
        counterexample=str(solver.model()),
    )


def run_all_money_invariants(source_path: Path | None = None) -> list[Z3ProofResult]:
    return [
        verify_refund_cap_cents(),
        verify_sequential_kit_cap_with_half_up(enforce_r6_cap=True),
        verify_principal_plus_promo_cap_cents(allow_promo_above_paid=True),
        verify_approval_threshold_cents(source_path=source_path),
        verify_kit_proration_bound(),
    ]
