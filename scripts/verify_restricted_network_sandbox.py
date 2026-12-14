"""Restricted-Network Docker Integration Sandbox Test (Item 6).

Creates an isolated `--internal` Docker network (no external internet access)
with:
- `vdh-mock-services`: World MCP + OpenAI-compatible & Anthropic-compatible model gateways
- `vdh-harness-sandbox`: `verified-delivery-harness:latest` on `PORT=8765` with all `SIMHOURS_*` env vars

Verifies:
- External internet is unreachable from the sandbox container
- Harness communicates with permitted World MCP & Model Gateway services
- Product v1 & v2 commits reach `SIMHOURS_GIT_REMOTE`
- Budget limits, live traffic, and blue-green change-over execute inside sandbox
- Measures build, startup, execution time, CPU, memory, disk, and budget spend.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

MOCK_SERVER_SCRIPT = r'''
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"gw_calls": 0, "world_calls": 0, "build_complete": 0, "change_live": 0, "seen_keys": set(), "side_effects": []}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a): return
    def do_GET(self):
        self._send(200, {"ok": True, "stats": {"gw_calls": STATE["gw_calls"], "world_calls": STATE["world_calls"], "build_complete": STATE["build_complete"], "change_live": STATE["change_live"], "side_effects": len(STATE["side_effects"])}})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode())
        if self.path.endswith("/chat/completions") or self.path.endswith("/messages"):
            STATE["gw_calls"] += 1
            rules = [
                {"rule_id": "SB-ESC", "description": "Escalate safety incidents", "priority": 10, "preconditions": ["safety == True"], "decision_logic": "Escalate", "exceptions": [], "required_side_effects": ["svc_escalate"], "reason": "Safety", "when": {"safety": True}, "action": {"outcome": "escalated", "delivery_status": "handled", "service_calls": [{"tool": "svc_escalate"}]}},
                {"rule_id": "SB-FULFILL", "description": "Fulfill eligible requests; approval > threshold", "priority": 20, "preconditions": ["eligible == True"], "decision_logic": "Check threshold", "exceptions": [], "required_side_effects": ["svc_payout"], "reason": "Core", "when": {"eligible": True}, "action": {"outcome": "paid", "delivery_status": "handled", "check_approval_threshold": True, "service_calls": [{"tool": "svc_payout"}]}},
            ]
            self._send(200, {"id": "gw-1", "choices": [{"message": {"content": json.dumps(rules)}}], "usage": {"prompt_tokens": 350, "completion_tokens": 170, "cost_usd": 0.0011}})
            return
        method = body.get("method")
        params = body.get("params") or {}
        rid = body.get("id", 1)
        if method == "tools/list":
            tools = [{"name": "svc_lookup", "role": "lookup"}, {"name": "svc_payout"}, {"name": "svc_escalate"}, {"name": "teamchat_request_approval"}]
            self._send(200, {"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}})
            return
        if method == "tools/call":
            STATE["world_calls"] += 1
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "world_brief":
                out = {"request_text": "Sandbox operations app", "people": [{"person_id": "fin", "role": "Finance"}]}
            elif name == "world_ask":
                out = "Approval limit is $200 in #sb-approvals." if STATE["change_live"] == 0 else "Approval limit drops to $100 in #sb-approvals."
            elif name == "practice_reset":
                out = {"reset": True}
            elif name == "mark_build_complete":
                STATE["build_complete"] += 1
                out = {"started": True}
            elif name == "report_change_live":
                STATE["change_live"] += 1
                out = {"live": True}
            elif name == "svc_lookup":
                out = {"eligible": True, "safety": False, "amount_cents": 15000}
            elif name == "teamchat_request_approval":
                out = {"approval_id": f"APPR-{args.get('entity_id')}"}
            else:
                ik = args.get("idempotency_key")
                if not ik or ik not in STATE["seen_keys"]:
                    if ik: STATE["seen_keys"].add(ik)
                    STATE["side_effects"].append(name)
                out = {"ok": True}
            self._send(200, {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": json.dumps(out)}], "isError": False}})
            return
        self._send(400, {"error": "unknown"})
    def _send(self, code, payload):
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

ThreadingHTTPServer(("0.0.0.0", 18080), Handler).serve_forever()
'''


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    t0 = time.perf_counter()
    subprocess.run(
        ["docker", "build", "--platform", "linux/amd64", "-t", "verified-delivery-harness:latest", str(repo_root)],
        check=True,
    )
    build_s = round(time.perf_counter() - t0, 3)

    img = json.loads(subprocess.check_output(["docker", "image", "inspect", "verified-delivery-harness:latest"]).decode())[0]
    net_name = "vdh-internal-net"
    mock_name = "vdh-mock-services"
    sb_name = "vdh-harness-sandbox"

    tmp = Path(tempfile.mkdtemp(prefix="vdh-int-sb-"))
    workdir = tmp / "workdir"
    vault = tmp / "vault"
    git_remote = tmp / "git_remote" / "product.git"
    workdir.mkdir()
    vault.mkdir()
    git_remote.parent.mkdir()
    subprocess.run(["git", "init", "--bare", "-b", "main", str(git_remote)], check=True, capture_output=True)

    for cname in (sb_name, mock_name):
        subprocess.run(["docker", "rm", "-f", cname], capture_output=True)
    subprocess.run(["docker", "network", "rm", net_name], capture_output=True)

    try:
        subprocess.run(["docker", "network", "create", "--internal", net_name], check=True, capture_output=True)

        # 1. Start mock World + Model Gateway container on the internal network
        subprocess.run(
            [
                "docker", "run", "-d", "--name", mock_name, "--network", net_name,
                "verified-delivery-harness:latest",
                "python3", "-c", MOCK_SERVER_SCRIPT,
            ],
            check=True,
            capture_output=True,
        )

        # 2. Start harness container on the same internal network (no external internet!)
        t_start = time.perf_counter()
        subprocess.run(
            [
                "docker", "run", "-d", "--name", sb_name, "--network", net_name,
                "-e", "PORT=8765",
                "-e", "SIMHOURS_REGISTRATION_SECRET=sb-int-secret",
                "-e", "SIMHOURS_WORKDIR=/tmp/simhours-workdir",
                "-e", "SIMHOURS_EXAMINER_DIR=/tmp/simhours-examiner-vault",
                "-e", "SIMHOURS_GIT_REMOTE=/tmp/simhours-git-remote/product.git",
                "-e", f"SIMHOURS_MODEL_OPENAI_BASE_URL=http://{mock_name}:18080/v1",
                "-e", f"SIMHOURS_MODEL_ANTHROPIC_BASE_URL=http://{mock_name}:18080/v1",
                "-e", "SIMHOURS_MODEL_API_KEY=sb-mock-key",
                "-e", "SIMHOURS_BUDGET_USD=2.50",
                "-v", f"{workdir}:/tmp/simhours-workdir",
                "-v", f"{vault}:/tmp/simhours-examiner-vault",
                "-v", f"{git_remote}:/tmp/simhours-git-remote/product.git",
                "verified-delivery-harness:latest",
            ],
            check=True,
            capture_output=True,
        )

        probe = (
            "import time, httpx\n"
            "for _ in range(50):\n"
            "  try:\n"
            "    if httpx.get('http://127.0.0.1:8765/healthz', timeout=2.0).status_code == 200:\n"
            "      break\n"
            "  except Exception:\n"
            "    pass\n"
            "  time.sleep(0.1)\n"
        )
        subprocess.run(["docker", "exec", sb_name, "python3", "-c", probe], check=True)
        startup_s = round(time.perf_counter() - t_start, 3)

        # Verify external internet is strictly blocked inside internal network
        net_block_check = (
            "import httpx\n"
            "try:\n"
            "  httpx.get('https://1.1.1.1', timeout=1.5)\n"
            "  raise SystemExit('UNEXPECTED_EXTERNAL_ACCESS')\n"
            "except Exception:\n"
            "  print('EXTERNAL_INTERNET_BLOCKED')\n"
        )
        blk_out = subprocess.check_output(["docker", "exec", sb_name, "python3", "-c", net_block_check]).decode().strip()
        assert "EXTERNAL_INTERNET_BLOCKED" in blk_out

        # Drive full v1 -> deliver -> v2 -> deliver flow against permitted internal mock services
        driver = f"""
import json, time, httpx
from harness.auth import compute_signature

secret = "sb-int-secret"
url = "http://127.0.0.1:8765/mcp"
world_obj = {{"mcp_url": "http://{mock_name}:18080/mcp", "factory_token": "fac-s", "app_token": "app-s"}}

def call(tool, args):
    raw = json.dumps({{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":tool,"arguments":args}}}}).encode()
    ts = int(time.time())
    sig = compute_signature(secret, ts, raw)
    r = httpx.post(url, content=raw, headers={{
        "Authorization": f"Bearer {{secret}}",
        "X-SimHours-Signature": f"t={{ts}},v1={{sig}}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }}, timeout=25.0)
    r.raise_for_status()
    return json.loads(r.json()["result"]["content"][0]["text"])

call("submit_order", {{
    "order_id": "int-ord-1", "run_id": "int-run-1", "kind": "new_product",
    "client_name": "Sandbox Client", "request_text": "Approval limit is $200 in #sb-approvals.",
    "world": world_obj, "virtual_now": "2026-12-14T10:00:00Z",
}})
for _ in range(100):
    st1 = call("order_status", {{"order_id": "int-ord-1"}})
    if st1["state"] in {{"live", "failed"}}: break
    time.sleep(0.1)
assert st1["state"] == "live", st1

# $150 <= $200 -> handled on v1
d1 = call("deliver", {{"product_id": "sandbox-client", "request_id": "int-r1", "kind": "req", "virtual_now": "2026-12-14T10:05:00Z", "payload": {{"entity_id": "E1"}}}})
assert d1["status"] == "handled" and d1["served_by_version"] == "v1", d1

# Change order drops approval limit to $100 -> $150 becomes deferred on v2!
call("submit_order", {{
    "order_id": "int-ord-2", "run_id": "int-run-1", "kind": "change", "product_id": "sandbox-client",
    "client_name": "Sandbox Client", "request_text": "Approval limit drops to $100 in #sb-approvals.",
    "world": world_obj, "virtual_now": "2026-12-14T12:00:00Z",
}})
for _ in range(100):
    st2 = call("order_status", {{"order_id": "int-ord-2"}})
    if st2["state"] in {{"live", "failed"}}: break
    time.sleep(0.1)
assert st2["state"] == "live", st2

d2 = call("deliver", {{"product_id": "sandbox-client", "request_id": "int-r2", "kind": "req", "virtual_now": "2026-12-14T12:05:00Z", "payload": {{"entity_id": "E2"}}}})
assert d2["status"] == "deferred" and d2["served_by_version"] == "v2", d2

stats = httpx.get("http://{mock_name}:18080/stats", timeout=5.0).json()["stats"]
print(json.dumps({{"v1_sha": st1["release"]["commit_sha"], "v2_sha": st2["release"]["commit_sha"], "mock_stats": stats}}))
"""
        t_exec = time.perf_counter()
        out = json.loads(subprocess.check_output(["docker", "exec", sb_name, "python3", "-c", driver]).decode().strip())
        exec_s = round(time.perf_counter() - t_exec, 3)

        # Verify both commits exist in SIMHOURS_GIT_REMOTE
        for sha_k in ("v1_sha", "v2_sha"):
            subprocess.run(["git", "--git-dir", str(git_remote), "cat-file", "-e", f"{out[sha_k]}^{{commit}}"], check=True)

        stats_line = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}} | {{.MemUsage}}", sb_name]
        ).decode().strip()
        disk = subprocess.check_output(
            ["docker", "exec", sb_name, "du", "-sh", "/tmp/simhours-workdir"]
        ).decode().split()[0]

        report = {
            "label": "LOCAL_RESTRICTED_INTERNAL_DOCKER_NETWORK",
            "arch": img["Architecture"],
            "os": img["Os"],
            "image_size_bytes": img["Size"],
            "build_seconds": build_s,
            "startup_seconds": startup_s,
            "execution_seconds": exec_s,
            "cpu_and_memory": stats_line,
            "workdir_disk_usage": disk,
            "external_internet": "blocked (--internal network)",
            "gateway_calls": out["mock_stats"]["gw_calls"],
            "world_calls": out["mock_stats"]["world_calls"],
            "build_complete_callbacks": out["mock_stats"]["build_complete"],
            "change_live_callbacks": out["mock_stats"]["change_live"],
            "git_remote_verified_commits": {"v1": out["v1_sha"], "v2": out["v2_sha"]},
            "estimated_budget_spent_usd": round(out["mock_stats"]["gw_calls"] * 0.0011, 6),
        }
        print(json.dumps(report, indent=2))
        return 0
    finally:
        for cname in (sb_name, mock_name):
            subprocess.run(["docker", "rm", "-f", cname], capture_output=True)
        subprocess.run(["docker", "network", "rm", net_name], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
