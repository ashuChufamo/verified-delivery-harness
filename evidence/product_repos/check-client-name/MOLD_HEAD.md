# Product Mold: check-client_name (`check-client-name` @ `v2`)

- **Domain**: `general_operations`
- **Virtual Now**: `2026-01-05T08:00:00+00:00`
- **Request**: check-request_text
- **Services**: N/A

## Business Objectives & Acceptance Criteria
- Objective: Automate routine workflow accurately with zero unauthorized side effects
- Acceptance: Zero policy breaches or unauthorized money movement
- Acceptance: Exactly-once side effects across retries and duplicates
- Acceptance: Zero dropped deliveries during blue-green change-over

## Decision Precedence
1. RULE-APPROVE-AND-FULFILL

## Explicit Defaults
- **approval_limit_cents** = `25000`: DEFAULT: Safe $250.00 approval limit when prose omitted an explicit threshold

## Conflicts Resolved
- None

## Business Rules
### RULE-APPROVE-AND-FULFILL [CONFIRMED] (`v2`, check `CHK-RULE-FULFILL`, priority `50`)
- **Description**: Fulfill eligible requests via domain_action; require approval in #approvals strictly above $250.00.
- **Source**: `brief` (conversations/check-client-name_check-run_id.jsonl#brief)
- **Preconditions**: eligible == True
- **Decision Logic**: Compute net cents; if > 25000 request approval in #approvals, else fulfill immediately
- **Exceptions**: Exactly $250.00 does not require approval
- **Side Effects**: None
- **Reason**: Primary fulfillment & dual-control threshold extracted from prose
