# Product Mold: Larkspur Pantry (`larkspur-pantry` @ `v2`)

- **Domain**: `general_operations`
- **Virtual Now**: `2026-03-10T13:00:00Z`
- **Request**: Two changes from now: refunds for missing items over €20 need Aoife's approval in #accounts (no approval was needed below €300 before), and spoiled items with a photo are refunded to the card instead of credited. Thursday's packing cutoff moves to Tuesday 12:00.
- **Services**: N/A

## Business Objectives & Acceptance Criteria
- Objective: Automate routine workflow accurately with zero unauthorized side effects
- Acceptance: Zero policy breaches or unauthorized money movement
- Acceptance: Exactly-once side effects across retries and duplicates
- Acceptance: Zero dropped deliveries during blue-green change-over

## Decision Precedence
1. R1
2. R2
3. R3

## Explicit Defaults
- None (all parameters confirmed by stakeholders)

## Conflicts Resolved
- None

## Business Rules
### R1 [CONFIRMED] (`v2`, check `CHK-R1`, priority `10`)
- **Description**: Process refund for missing items within 7 days of delivery.
- **Source**: `policy_docs` (conversations/larkspur-pantry_01a29080-46d4-7654-889d-d90d97c58b38.jsonl#brief)
- **Preconditions**: None
- **Decision Logic**: 
- **Exceptions**: Office accounts receive credit instead of refund
- **Side Effects**: None
- **Reason**: Policy states missing items are refunded to card within 7 days; items over €20 require Aoife's approval.

### R2 [CONFIRMED] (`v2`, check `CHK-R2`, priority `10`)
- **Description**: Process refund for spoiled items with photo within 7 days of delivery.
- **Source**: `policy_docs` (conversations/larkspur-pantry_01a29080-46d4-7654-889d-d90d97c58b38.jsonl#brief)
- **Preconditions**: None
- **Decision Logic**: 
- **Exceptions**: Office accounts receive credit instead of refund
- **Side Effects**: None
- **Reason**: Spoiled items with photo are refunded to card.

### R3 [CONFIRMED] (`v2`, check `CHK-R3`, priority `20`)
- **Description**: Allow subscription changes if requested at least 48 hours before delivery.
- **Source**: `policy_docs` (conversations/larkspur-pantry_01a29080-46d4-7654-889d-d90d97c58b38.jsonl#brief)
- **Preconditions**: None
- **Decision Logic**: 
- **Exceptions**: None
- **Side Effects**: None
- **Reason**: Policy allows changes up to 48 hours before delivery day.
