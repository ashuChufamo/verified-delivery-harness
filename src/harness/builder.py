"""Autonomous product code generator and bounded repair engine."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.mold import Mold, validate_mold


@dataclass(frozen=True)
class BuildArtifact:
    repo_dir: Path
    app_path: Path
    mold_path: Path
    smoke_test_path: Path


class AutonomousBuilder:
    """Synthesizes standalone executable product code directly from a validated Mold."""

    def analyze_and_plan(self, mold: Mold) -> dict[str, Any]:
        validate_mold(mold)
        return {
            "product_id": mold.product_id,
            "domain": mold.domain,
            "version": mold.version,
            "rule_count": len(mold.rules),
            "default_count": len(mold.explicit_defaults),
            "precedence": mold.decision_precedence,
            "strategy": "deterministic_mold_runtime_with_untrusted_nlu_separation",
        }

    def generate(
        self,
        *,
        repo_dir: Path,
        mold: Mold,
        order_id: str,
        broken_mutant_mode: str | None = None,
    ) -> BuildArtifact:
        """Emit mold.json, MOLD.md, standalone executable app.py, and unit smoke tests."""
        repo_dir.mkdir(parents=True, exist_ok=True)
        mold_json_path, _ = mold.write_to_repo(repo_dir)

        app_path = repo_dir / "app.py"
        smoke_path = repo_dir / "test_app_smoke.py"

        # Standalone executable app module with zero examiner/vault dependencies!
        mutant_hook = ""
        if broken_mutant_mode == "bad_approval_cmp":
            mutant_hook = "\n# MUTANT INJECTED: broken >= threshold\nMUTANT_MODE = 'bad_approval_cmp'\n"
        elif broken_mutant_mode == "bad_window":
            mutant_hook = "\n# MUTANT INJECTED: shortened window\nMUTANT_MODE = 'bad_window'\n"
        else:
            mutant_hook = "\nMUTANT_MODE = None\n"

        app_code = f'''"""Standalone generated product application for {mold.product_id} ({mold.version})."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness.db import HarnessDB
from harness.policy_runtime import MoldDrivenApp
from harness.products.halden_trail import PolicyConfig, evaluate_halden_trail, extract_customer_signals

PRODUCT_ID = {mold.product_id!r}
VERSION = {mold.version!r}
DOMAIN = {mold.domain!r}
ORDER_ID = {order_id!r}
{mutant_hook}

def load_mold() -> dict[str, Any]:
    return json.loads((Path(__file__).resolve().parent / "mold.json").read_text(encoding="utf-8"))


def evaluate_policy_snapshot(
    *,
    order: dict[str, Any] | None,
    customer_returns_90d: int,
    message: str,
    virtual_now: str,
    returned_line_ids: list[str] | None = None,
    returned_kit_parts: list[str] | None = None,
    replacement_in_stock: bool = True,
) -> dict[str, Any]:
    """Pure entrypoint used by isolated subprocess examination and local checks."""
    mold = load_mold()
    pol = PolicyConfig.from_mold(mold)
    if MUTANT_MODE == "bad_window":
        pol = PolicyConfig(**{{**pol.__dict__, "default_window_days": max(1, pol.default_window_days - 1)}})
    sigs = extract_customer_signals(message)
    dec = evaluate_halden_trail(
        order=order,
        customer_returns_90d=customer_returns_90d,
        signals=sigs,
        virtual_now=virtual_now,
        policy=pol,
        returned_line_ids=returned_line_ids,
        returned_kit_parts=returned_kit_parts,
        replacement_in_stock=replacement_in_stock,
    )
    req_app = dec.requires_approval
    if MUTANT_MODE == "bad_approval_cmp" and dec.outcome_kind in {{"refund", "store_credit"}}:
        req_app = dec.payout_cents >= pol.approval_limit_cents
    return {{
        "outcome_kind": dec.outcome_kind,
        "requires_approval": req_app,
        "payout_cents": dec.payout_cents,
        "principal_payout_cents": dec.principal_payout_cents,
        "promo_bonus_cents": dec.promo_bonus_cents,
        "shipping_refund_cents": dec.shipping_refund_cents,
        "label_fee_cents": dec.label_fee_cents,
        "free_label": dec.free_label,
        "clauses": dec.clauses,
        "helpdesk_status": dec.helpdesk_status,
        "reply_text": dec.reply_text,
    }}


def create_runtime(db: HarnessDB, call_service: Any) -> MoldDrivenApp:
    return MoldDrivenApp(
        db=db,
        product_id=PRODUCT_ID,
        mold=load_mold(),
        call_service=call_service,
    )
'''
        app_path.write_text(app_code, encoding="utf-8")

        smoke_code = f'''"""Generated builder self-test (no access to examiner holdouts)."""
from pathlib import Path
import json

def test_mold_present():
    mold = json.loads((Path(__file__).resolve().parent / "mold.json").read_text(encoding="utf-8"))
    assert mold["product_id"] == {mold.product_id!r}
    assert mold["version"] == {mold.version!r}
    assert len(mold["rules"]) >= 1
'''
        smoke_path.write_text(smoke_code, encoding="utf-8")

        return BuildArtifact(
            repo_dir=repo_dir,
            app_path=app_path,
            mold_path=mold_json_path,
            smoke_test_path=smoke_path,
        )
