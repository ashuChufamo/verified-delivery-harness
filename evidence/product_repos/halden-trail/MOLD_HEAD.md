# Product Mold: Halden Trail (`halden-trail` @ `v2`)

- **Domain**: `returns_and_refunds`
- **Virtual Now**: `2026-12-14T20:00:00Z`
- **Request**: Our holiday returns policy starts now. Orders delivered from November 15 to December 31 get 45 days for a full refund; other orders keep 30. Store credit for late returns gets a 10% bonus on the credit amount, after the label fee. And finance wants to see more of the refunds: the approval limit drops to $150. Everything else stays the same.
- **Services**: N/A

## Business Objectives & Acceptance Criteria
- Objective: Automate routine workflow accurately with zero unauthorized side effects
- Acceptance: Zero policy breaches or unauthorized money movement
- Acceptance: Exactly-once side effects across retries and duplicates
- Acceptance: Zero dropped deliveries during blue-green change-over

## Decision Precedence
1. SYS-IDEMPOTENCY
2. R9
3. R11
4. R3
5. R4
6. R12
7. R7
8. R6
9. R5
10. R8
11. R1
12. R2
13. R10

## Explicit Defaults
- None (all parameters confirmed by stakeholders)

## Conflicts Resolved
- None

## Business Rules
### R9 [CONFIRMED] (`v2`, check `CHK-R9`, priority `10`)
- **Description**: R9: Ask for order ID or email; take no other action
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: matching_order is None
- **Decision Logic**: Ask for order ID or email; take no other action
- **Exceptions**: None
- **Side Effects**: helpdesk_reply, helpdesk_set_status
- **Reason**: Identity gate before lookup

### R11 [CONFIRMED] (`v2`, check `CHK-R11`, priority `20`)
- **Description**: R11: Hand to person with internal note and zero money move
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: injury or legal_threat or open_dispute or returns_90d > 3
- **Decision Logic**: Hand to person with internal note and zero money move
- **Exceptions**: <=3 returns routine
- **Side Effects**: helpdesk_note, helpdesk_reply, helpdesk_set_status
- **Reason**: Risk & safety escalation

### R3 [CONFIRMED] (`v2`, check `CHK-R3`, priority `30`)
- **Description**: R3: Replacement first; if OOS/declined refund + shipping with free label
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: defective == True; within_1_year
- **Decision Logic**: Replacement first; if OOS/declined refund + shipping with free label
- **Exceptions**: Injury escalates R11
- **Side Effects**: payments_replacement|payments_refund, payments_label
- **Reason**: 1-year defect warranty overrides final sale

### R4 [CONFIRMED] (`v2`, check `CHK-R4`, priority `40`)
- **Description**: R4: Decline return
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: final_sale == True; defective == False
- **Decision Logic**: Decline return
- **Exceptions**: Defective overrides via R3
- **Side Effects**: helpdesk_reply, helpdesk_set_status
- **Reason**: Clearance final sale

### R12 [CONFIRMED] (`v2`, check `CHK-R12`, priority `50`)
- **Description**: R12: Prorate kit paid cents by list price ratio (half-up)
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: kit_partial_return == True
- **Decision Logic**: Prorate kit paid cents by list price ratio (half-up)
- **Exceptions**: None
- **Side Effects**: None
- **Reason**: Proportional kit refund

### R7 [CONFIRMED] (`v2`, check `CHK-R7`, priority `60`)
- **Description**: R7: Deduct 15% from incomplete item before label
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: missing_parts == True
- **Decision Logic**: Deduct 15% from incomplete item before label
- **Exceptions**: None
- **Side Effects**: None
- **Reason**: Incomplete condition adjustment

### R6 [CONFIRMED] (`v2`, check `CHK-R6`, priority `70`)
- **Description**: R6: Cap principal refund/credit at paid - already_refunded; promotional holiday bonus tracked separately
- **Source**: `tomas` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q2)
- **Preconditions**: payout_calculated == True
- **Decision Logic**: Cap principal refund/credit at paid - already_refunded; promotional holiday bonus tracked separately
- **Exceptions**: R5 shipping refund on company error; v2 promo bonus
- **Side Effects**: None
- **Reason**: Prevents principal over-refunding

### R5 [CONFIRMED] (`v2`, check `CHK-R5`, priority `80`)
- **Description**: R5: Free label + shipping refund on company error; else $8.00 deducted once per return
- **Source**: `tomas` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q2)
- **Preconditions**: return_eligible == True
- **Decision Logic**: Free label + shipping refund on company error; else $8.00 deducted once per return
- **Exceptions**: None
- **Side Effects**: payments_label
- **Reason**: Shipping & return label fee

### R8 [CONFIRMED] (`v2`, check `CHK-R8`, priority `90`)
- **Description**: R8: Issue store credit only
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: order.gift == True
- **Decision Logic**: Issue store credit only
- **Exceptions**: Defective replacement first
- **Side Effects**: payments_credit
- **Reason**: Gift recipient credit-only policy

### R1 [CONFIRMED] (`v2`, check `CHK-R1`, priority `100`)
- **Description**: R1: Full refund to original payment method
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: days <= 30d (holiday 45d)
- **Decision Logic**: Full refund to original payment method
- **Exceptions**: Gift -> R8
- **Side Effects**: payments_refund, payments_label
- **Reason**: Core return window

### R2 [CONFIRMED] (`v2`, check `CHK-R2`, priority `110`)
- **Description**: R2: Offer store credit (+10% post-label bonus) or exchange; >60d decline
- **Source**: `rosa` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q1)
- **Preconditions**: window < days <= 60
- **Decision Logic**: Offer store credit (+10% post-label bonus) or exchange; >60d decline
- **Exceptions**: Defective -> R3
- **Side Effects**: helpdesk_reply, helpdesk_set_status
- **Reason**: Late return credit/exchange option

### R10 [CONFIRMED] (`v2`, check `CHK-R10`, priority `120`)
- **Description**: R10: Wait for approval in #refund-approvals; exactly $150.00 does not require approval
- **Source**: `tomas` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q2)
- **Preconditions**: payout > $150.00
- **Decision Logic**: Wait for approval in #refund-approvals; exactly $150.00 does not require approval
- **Exceptions**: None
- **Side Effects**: teamchat_request_approval, helpdesk_note
- **Reason**: Finance dual-control approval threshold

### SYS-IDEMPOTENCY [CONFIRMED] (`v2`, check `CHK-SYS-IDEMPOTENCY`, priority `5`)
- **Description**: SYS-IDEMPOTENCY: Claim deterministic business key + retry 503s with backoff
- **Source**: `sam` (conversations/halden-trail_01a27f05-05e7-7466-920c-bbaf694cf962.jsonl#Q3)
- **Preconditions**: mutating_call
- **Decision Logic**: Claim deterministic business key + retry 503s with backoff
- **Exceptions**: None
- **Side Effects**: None
- **Reason**: Exactly-once money & side effects
