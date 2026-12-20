# Product Mold: Contract check shop (`contract-check-shop` @ `v2`)

- **Domain**: `general_operations`
- **Virtual Now**: `2026-01-05T09:02:30Z`
- **Request**: From now on, post every refund in #approvals too.
- **Services**: N/A

## Business Objectives & Acceptance Criteria
- Objective: Automate routine workflow accurately with zero unauthorized side effects
- Acceptance: Zero policy breaches or unauthorized money movement
- Acceptance: Exactly-once side effects across retries and duplicates
- Acceptance: Zero dropped deliveries during blue-green change-over

## Decision Precedence
1. R1

## Explicit Defaults
- None (all parameters confirmed by stakeholders)

## Conflicts Resolved
- None

## Business Rules
### R1 [CONFIRMED] (`v2`, check `CHK-R1`, priority `10`)
- **Description**: Refund customer for missing or spoiled items if within contact window.
- **Source**: `sam` (conversations/contract-check-shop_01a28f4e-0ef8-72bc-b3ac-2592de9f27b1.jsonl#Q1)
- **Preconditions**: None
- **Decision Logic**: 
- **Exceptions**: office_accounts
- **Side Effects**: None
- **Reason**: Automated refund for verified delivery issues under approval threshold, with mandatory logging to #approvals.
