from pathlib import Path

from harness.z3_checks import (
    extract_approval_operator_from_source,
    run_all_money_invariants,
    verify_approval_threshold_cents,
    verify_principal_plus_promo_cap_cents,
    verify_refund_cap_cents,
    verify_sequential_kit_cap_with_half_up,
)


def test_default_money_invariants_proved():
    results = run_all_money_invariants()
    assert len(results) == 5
    assert all(r.proved for r in results), results


def test_sequential_kit_half_up_without_r6_produces_counterexample():
    # Without R6 cap, two 50/100 kit parts on $0.01 (1 cent) round half-up to 1+1 = 2 > 1!
    unsafe = verify_sequential_kit_cap_with_half_up(enforce_r6_cap=False)
    assert unsafe.proved is False
    assert unsafe.counterexample is not None

    # With R6 cap enforced, cumulative payout never exceeds kit_paid
    safe = verify_sequential_kit_cap_with_half_up(enforce_r6_cap=True)
    assert safe.proved is True


def test_promo_bonus_disallowed_above_paid_produces_counterexample():
    # Proves non-tautologically that 10% promo bonus CAN exceed paid cap unless accounted separately
    res = verify_principal_plus_promo_cap_cents(allow_promo_above_paid=False)
    assert res.proved is False
    assert res.counterexample is not None


def test_ast_extracted_approval_operator_catches_mutant(tmp_path: Path):
    prod_file = Path(__file__).resolve().parents[1] / "src" / "harness" / "products" / "halden_trail.py"
    assert extract_approval_operator_from_source(prod_file) == ">"
    assert verify_approval_threshold_cents(source_path=prod_file).proved is True

    # Write a mutant generated app.py with bad_approval_cmp (>=) and prove Z3 extracts & rejects it!
    bad_app = tmp_path / "bad_app.py"
    bad_app.write_text("MUTANT_MODE = 'bad_approval_cmp'\n", encoding="utf-8")
    res = verify_approval_threshold_cents(source_path=bad_app)
    assert res.proved is False
    assert res.counterexample is not None


def test_mutant_uncapped_refund_caught_by_z3():
    res = verify_refund_cap_cents(lambda paid, already, req: req)
    assert res.proved is False
    assert res.counterexample is not None
