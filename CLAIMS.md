# Claims & Known Gaps

## Verified Claims (Phase 0 & Phase 1)
- Factory contract v1 MCP server (`describe`, `submit_order`, `order_status`, `deliver`) and Bearer + HMAC-SHA256 authentication implemented and covered by pytest (`tests/test_auth.py`, `tests/test_front_door_mcp.py`).
- Transactional SQLite transport + business idempotency, budget kill switch, Z3 money-invariant checks, examiner vault isolation, and blue-green traffic switching implemented and covered by pytest.

## Known Gaps (Current Phase 1 Vertical Slice)
- **Discovery & App Synthesis Depth**: Currently implements the vertical-slice discovery (`world_brief`) and baseline deterministic runtime stub; multi-round `world_ask` questioning, Halden Trail domain policy engine, and LLM-assisted NLU/code generation for arbitrary Friday clients are scheduled for Phase 2 and Phase 3.
- **Sim Hours Live Verification**: Contract check scenario and Halden Trail scenario have not yet been executed against Sim Hours (awaiting registration authorization and `ngrok` tunnel activation).
- **Docker Build Verification**: `Dockerfile` (`linux/amd64`) has been authored; container build and sandbox smoke run remain to be executed.
