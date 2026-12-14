from harness.z3_checks import (
    run_all_money_invariants,
    verify_approval_threshold_cents,
    verify_refund_cap_cents,
)


def test_default_money_invariants_proved():
    results = run_all_money_invariants()
    assert all(r.proved for r in results), results


def test_mutant_uncapped_refund_caught_by_z3():
    res = verify_refund_cap_cents(lambda paid, already, req: req)
    assert res.proved is False
    assert res.counterexample is not None


def test_mutant_inclusive_approval_threshold_caught_by_z3():
    # Bug: >= limit instead of > limit ($250 exactly should NOT require approval)
    res = verify_approval_threshold_cents(lambda amount, limit: amount >= limit)
    assert res.proved is False
    assert res.counterexample is not None
