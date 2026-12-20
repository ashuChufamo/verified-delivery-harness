#!/usr/bin/env python3
"""Audit mold provenance against the actual stakeholder transcript.

Re-derives the evidence status of every mold rule and learned parameter
from the recorded transcript + client request text, using the SAME
matching logic as `discovery._compile_mold` (`fact_evidence_patterns`,
`rule_evidence_status`). Emits a per-mold audit record so an over-claimed
`confirmed` status — like run-8's spoiled-refund rule — is detectable
rather than taken on faith.

Statuses:
- confirmed           literal support in transcript or client request text
- inferred            stakeholder answered but content is model-composed
- default             no supporting evidence at all
- unresolved_conflict transcript evidence contradicts the molded value

Usage:
    audit_mold_provenance.py --mold MOLD.json --transcript CONV.jsonl \
        [--out AUDIT.json] [--strict]

`--strict` exits non-zero when the recorded mold over-claims:
a confirmed parameter without supporting evidence, a conflicting rule
marked confirmed, an inferred parameter presented as confirmed, or a
default lacking an `explicit_defaults` provenance record.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from harness.discovery import DiscoveryEngine as Discovery  # noqa: E402

_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _answer_text(ans: Any) -> str:
    if isinstance(ans, dict):
        return str(ans.get("reply") or ans.get("text") or "")
    return str(ans or "")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text) if s.strip()]


def _supporting_quote(answer: str, blob: str) -> str:
    """Return the answer sentence sharing the most content tokens with blob."""
    toks = {t for t in re.split(r"[^a-z0-9]+", blob.lower()) if len(t) >= 4}
    best, best_n = "", 0
    for s in _sentences(answer):
        n = sum(1 for t in toks if t in s.lower())
        if n > best_n:
            best, best_n = s, n
    return best


def _value_mentioned(value: Any, blob: str) -> bool:
    """Numeric/list/scalar value literally appears in the evidence blob."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        v = float(value)
        cents = v / 100 if v >= 100 else v
        cands = {str(int(v)), f"{v:g}", f"{cents:g}", f"{cents:.2f}", f"{cents:.0f}"}
        return any(re.search(rf"(?<![\d.]){re.escape(c)}(?![\d.])", blob) for c in cands)
    if isinstance(value, str):
        return bool(value) and value.lower() in blob
    if isinstance(value, list):
        return all(isinstance(v, str) and v.lower() in blob for v in value) if value else False
    return False


def _day_conflicts(mold_days: Any, blob: str) -> str | None:
    """Compare molded delivery_days against day names stated in the transcript."""
    stated = set(re.findall(r"\b(" + "|".join(_DAYS) + r")s?\b", blob))
    # Prefer an explicit "we pack/deliver N days ... <days>" enumeration.
    pack = re.search(r"(?:pack|deliver|delivery days?)[^.]{0,80}", blob)
    if pack:
        stated_in_pack = set(re.findall(r"\b(" + "|".join(_DAYS) + r")s?\b", pack.group(0)))
        if stated_in_pack:
            stated = stated_in_pack
    if not stated or not isinstance(mold_days, list):
        return None
    molded = {str(d).lower() for d in mold_days}
    if molded != stated:
        return (
            f"transcript states delivery days {sorted(stated)} but mold records "
            f"{sorted(molded)}"
        )
    return None


def _outcome_conflict(mold_outcome: Any, blob: str) -> str | None:
    """Spoiled/damaged payout: transcript names credit while mold says refund."""
    if not isinstance(mold_outcome, str):
        return None
    mo = mold_outcome.lower()
    if mo == "refund" and re.search(r"store credit|credit note|\bcredit\b", blob) and not re.search(
        r"spoiled[^.]{0,60}refund|refund[^.]{0,60}spoiled", blob
    ):
        return "transcript assigns spoiled/damaged items store credit, mold records refund"
    return None


def _cutoff_conflict(mold_overrides: Any, blob: str) -> str | None:
    """Compare molded cutoff_overrides against stated 'X boxes close D HH:MM'."""
    if not isinstance(mold_overrides, dict):
        return None
    stated: dict[str, str] = {}
    for m in re.finditer(
        r"(" + "|".join(_DAYS) + r")s?\s+boxes?\s+close\s+(" + "|".join(_DAYS) + r")s?\s+(\d{1,2}:\d{2})",
        blob,
    ):
        stated[m.group(1)] = f"{m.group(2)} {m.group(3)}"
    if not stated:
        return None
    molded = {str(k).lower(): str(v).lower() for k, v in mold_overrides.items()}
    problems = []
    for day, when in stated.items():
        mv = molded.get(day)
        if mv is None:
            problems.append(f"missing cutoff {day}->{when}")
        elif when not in mv and mv not in when:
            problems.append(f"{day}: transcript {when} vs mold {mv}")
    extra = set(molded) - set(stated)
    if extra:
        problems.append(f"mold records cutoffs for {sorted(extra)} with no transcript support")
    return "; ".join(problems) or None


def _notice_conflict(mold_hours: Any, blob: str) -> str | None:
    """Molded min_notice_hours vs transcript calling that figure outdated/wrong."""
    if not isinstance(mold_hours, (int, float)) or mold_hours <= 0:
        return None
    hrs = int(mold_hours)
    if re.search(rf"{hrs}\s*(?:hours?|hrs?)\b[^.]{{0,60}}(out of date|outdated|wrong|stale)", blob) or re.search(
        r"(out of date|outdated|wrong|stale)[^.]{0,60}" + rf"{hrs}\s*(?:hours?|hrs?)", blob
    ):
        return f"transcript explicitly calls the {hrs}h notice figure out of date, mold keeps it"
    return None


def audit_mold(mold: dict[str, Any], transcript: list[dict[str, Any]]) -> dict[str, Any]:
    """Re-derive evidence status for every rule and learned parameter."""
    answers_by_person: dict[str, str] = {}
    refs_by_person: dict[str, str] = {}
    transcript_path = transcript[0].get("_source", "transcript") if transcript else "transcript"
    for idx, t in enumerate(transcript):
        pid = str(t.get("person_id") or t.get("role") or "unknown")
        ans = _answer_text(t.get("answer"))
        answers_by_person[pid] = (answers_by_person.get(pid, "") + " " + ans).strip()
        refs_by_person.setdefault(pid, f"{transcript_path}#{idx}")
    qa_blob = " ".join(answers_by_person.values()).lower()
    request_text = str(mold.get("request_text") or "")
    request_blob = request_text.lower()
    fact_patterns = Discovery.fact_evidence_patterns()
    recorded_defaults = {d.get("field") for d in mold.get("explicit_defaults") or []}
    entries: list[dict[str, Any]] = []

    def _add(**kw: Any) -> None:
        entries.append(kw)

    # --- learned parameters / policy facts ---
    lp = mold.get("learned_params") or {}
    pf = dict(lp.get("policy_facts") or mold.get("policy_facts") or {})
    scalar_params = {
        k: lp.get(k)
        for k in (
            "approval_limit_cents",
            "approval_channel",
            "default_window_days",
            "late_window_days",
            "label_fee_cents",
            "max_routine_returns_90d",
        )
        if lp.get(k) is not None
    }
    for key, val in sorted({**scalar_params, **{f"policy_facts.{k}": v for k, v in pf.items()}}.items()):
        fact_key = key.split(".", 1)[-1]
        pat = fact_patterns.get(fact_key)
        confirmed_by, stakeholder, ref, quote = None, None, None, ""
        if pat:
            for pid, ans in answers_by_person.items():
                if re.search(pat, ans.lower()):
                    confirmed_by = "stakeholder_transcript"
                    stakeholder, ref = pid, refs_by_person[pid]
                    quote = _supporting_quote(ans, f"{fact_key} {val}")
                    break
            if confirmed_by is None and re.search(pat, request_blob):
                confirmed_by = "client_request_text"
                quote = _supporting_quote(request_text, f"{fact_key} {val}")
        value_backed = _value_mentioned(val, qa_blob) or _value_mentioned(val, request_blob)
        conflict = None
        if fact_key == "spoiled_photo_outcome":
            conflict = _outcome_conflict(val, qa_blob)
        elif fact_key == "missing_item_outcome":
            conflict = _outcome_conflict(val, qa_blob) if str(val).lower() == "credit" else None
        elif fact_key == "delivery_days":
            conflict = _day_conflicts(val, qa_blob)
        elif fact_key == "cutoff_overrides":
            conflict = _cutoff_conflict(val, qa_blob)
        elif fact_key == "min_notice_hours":
            conflict = _notice_conflict(val, qa_blob)
        if conflict:
            status = "unresolved_conflict"
        elif confirmed_by and (value_backed or not isinstance(val, (int, float, list, dict))):
            status = "confirmed"
        elif confirmed_by:
            # topic mentioned but the exact value isn't: modeled inference
            status = "inferred"
        else:
            status = "default"
        has_default_record = key in recorded_defaults or f"policy_facts.{fact_key}" in recorded_defaults
        _add(
            id=key,
            kind="parameter",
            stakeholder=stakeholder,
            transcript_ref=ref,
            supporting_quote=quote or None,
            recorded_value=val,
            computed_status=status,
            confirmed_by=confirmed_by,
            conflicting_evidence=conflict,
            resolution_rationale=(
                "recorded as explicit default" if status == "default" and has_default_record
                else "transcript overrides modeled value; conservative fallback applied"
                if status == "unresolved_conflict"
                else "literal evidence supports value" if status == "confirmed"
                else "model-composed value; stakeholder evidence is topical, not literal"
            ),
            has_explicit_default_record=has_default_record,
            confidence={"confirmed": "high", "inferred": "medium", "default": "low", "unresolved_conflict": "conflict"}[status],
            limitation=(
                "artifact cannot distinguish llm_analysis vs builtin_fallback provenance"
                if status != "confirmed" else None
            ),
        )

    # --- rules ---
    for r in mold.get("rules") or []:
        src = str(r.get("source_stakeholder") or "")
        ans = answers_by_person.get(src, "")
        blob = " ".join(
            [
                str(r.get("description") or ""),
                " ".join(str(p) for p in r.get("preconditions", []) or []),
                str(r.get("decision_logic") or ""),
            ]
        )
        status = Discovery.rule_evidence_status(blob, ans)
        conflict = None
        if status == "confirmed" or ans:
            # rule outcome contradicts its own stakeholder's statement?
            spoiled_ctx = re.findall(r"[^.]{0,80}spoiled[^.]{0,80}", ans.lower())
            if any("credit" in c for c in spoiled_ctx) and re.search(
                r"spoiled[^.]{0,60}refund|refund[^.]{0,60}spoiled", blob.lower()
            ) and not re.search(r"credit", blob.lower()):
                conflict = f"{src} states spoiled items get store credit; rule says refund"
                status = "unresolved_conflict"
        _add(
            id=r.get("rule_id"),
            kind="rule",
            stakeholder=src or None,
            transcript_ref=refs_by_person.get(src),
            supporting_quote=_supporting_quote(ans, blob) if ans else None,
            recorded_value=str(r.get("description") or "")[:200],
            recorded_status=r.get("status"),
            computed_status=status,
            conflicting_evidence=conflict,
            resolution_rationale=(
                "stakeholder statement contradicts rule outcome; transcript should win or the claim must defer"
                if status == "unresolved_conflict"
                else None
            ),
            has_explicit_default_record=f"rule:{r.get('rule_id')}" in recorded_defaults,
            confidence={"confirmed": "high", "inferred": "medium", "default": "low", "unresolved_conflict": "conflict"}[status],
        )

    # --- explicit defaults audit: every non-confirmed param needs a record ---
    for d in mold.get("explicit_defaults") or []:
        _add(
            id=d.get("field"),
            kind="explicit_default_record",
            recorded_value=d.get("value"),
            computed_status="recorded",
            provenance=d.get("provenance"),
            resolution_rationale=d.get("reason"),
        )

    resolved_fields = {c.get("field") for c in mold.get("conflicts_resolved") or []}
    overclaims = []
    for e in entries:
        if e.get("kind") != "explicit_default_record":
            rec = e.get("recorded_status")
            comp = e.get("computed_status")
            if rec == "confirmed" and comp != "confirmed":
                overclaims.append(f"{e['id']}: recorded confirmed but computed {comp}")
            if comp == "unresolved_conflict" and rec == "confirmed":
                overclaims.append(f"{e['id']}: conflicting evidence marked confirmed")
            if comp in {"default", "inferred"} and not e.get("has_explicit_default_record") and e["kind"] == "parameter":
                overclaims.append(f"{e['id']}: {comp} parameter lacks explicit_defaults record")
            if (
                e["kind"] == "parameter"
                and comp == "unresolved_conflict"
                and e["id"] not in resolved_fields
                and f"policy_facts.{e['id'].split('.', 1)[-1]}" not in resolved_fields
            ):
                overclaims.append(
                    f"{e['id']}: molded value contradicts transcript and no conflicts_resolved record exists"
                )
    return {
        "product_id": mold.get("product_id"),
        "domain": mold.get("domain"),
        "policy_version": mold.get("version") or mold.get("policy_version"),
        "stakeholders_answered": sorted(answers_by_person),
        "entries": entries,
        "overclaims": overclaims,
        "verdict": "fail" if overclaims else "pass",
    }


def _load_transcript(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text().splitlines():
        if line.strip():
            d = json.loads(line)
            d["_source"] = path.name
            rows.append(d)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mold", required=True, type=Path)
    ap.add_argument("--transcript", required=True, type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()
    mold = json.loads(args.mold.read_text())
    transcript = _load_transcript(args.transcript)
    report = audit_mold(mold, transcript)
    text = json.dumps(report, indent=1, sort_keys=False)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)
    return 1 if args.strict and report["overclaims"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
