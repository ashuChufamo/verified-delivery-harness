"""Restricted-network Docker sandbox verification for linux/amd64 image.

Tests all SIMHOURS_* environment variables inside a `--network none` container:
- PORT, SIMHOURS_WORKDIR, SIMHOURS_EXAMINER_DIR, SIMHOURS_GIT_REMOTE,
  SIMHOURS_MODEL_OPENAI_BASE_URL, SIMHOURS_MODEL_ANTHROPIC_BASE_URL,
  SIMHOURS_MODEL_API_KEY, SIMHOURS_BUDGET_USD, SIMHOURS_REGISTRATION_SECRET
- Verifies both initial (v1) and change (v2) commits reach SIMHOURS_GIT_REMOTE
- Records build time, startup time, execution time, memory, and disk usage.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    t_build0 = time.perf_counter()
    subprocess.run(
        ["docker", "build", "--platform", "linux/amd64", "-t", "verified-delivery-harness:latest", str(repo_root)],
        check=True,
    )
    build_s = round(time.perf_counter() - t_build0, 3)

    img_info = json.loads(
        subprocess.check_output(["docker", "image", "inspect", "verified-delivery-harness:latest"]).decode()
    )[0]

    tmp = Path(tempfile.mkdtemp(prefix="vdh-sandbox-"))
    workdir = tmp / "workdir"
    vault = tmp / "vault"
    git_remote = tmp / "git_remote" / "product.git"
    workdir.mkdir()
    vault.mkdir()
    git_remote.parent.mkdir()
    subprocess.run(["git", "init", "--bare", "-b", "main", str(git_remote)], check=True, capture_output=True)

    cname = "vdh-restricted-sandbox"
    subprocess.run(["docker", "rm", "-f", cname], capture_output=True)
    secret = "sandbox-secret"

    try:
        t_start0 = time.perf_counter()
        subprocess.run(
            [
                "docker", "run", "-d", "--name", cname,
                "--network", "none",
                "-e", "PORT=8765",
                "-e", f"SIMHOURS_REGISTRATION_SECRET={secret}",
                "-e", "SIMHOURS_WORKDIR=/tmp/simhours-workdir",
                "-e", "SIMHOURS_EXAMINER_DIR=/tmp/simhours-examiner-vault",
                "-e", "SIMHOURS_GIT_REMOTE=/tmp/simhours-git-remote/product.git",
                "-e", "SIMHOURS_MODEL_OPENAI_BASE_URL=http://127.0.0.1:18080/v1",
                "-e", "SIMHOURS_MODEL_ANTHROPIC_BASE_URL=http://127.0.0.1:18080/v1",
                "-e", "SIMHOURS_MODEL_API_KEY=sandbox-mock-key",
                "-e", "SIMHOURS_BUDGET_USD=2.50",
                "-v", f"{workdir}:/tmp/simhours-workdir",
                "-v", f"{vault}:/tmp/simhours-examiner-vault",
                "-v", f"{git_remote}:/tmp/simhours-git-remote/product.git",
                "verified-delivery-harness:latest",
            ],
            check=True,
            capture_output=True,
        )

        # Wait for health inside the --network=none container
        probe = (
            "import time, httpx\n"
            "for _ in range(50):\n"
            "  try:\n"
            "    r = httpx.get('http://127.0.0.1:8765/healthz', timeout=2.0)\n"
            "    if r.status_code == 200:\n"
            "      print(r.text)\n"
            "      break\n"
            "  except Exception:\n"
            "    pass\n"
            "  time.sleep(0.1)\n"
        )
        subprocess.run(["docker", "exec", cname, "python3", "-c", probe], check=True, capture_output=True)
        startup_s = round(time.perf_counter() - t_start0, 3)

        # Run inside-container sandbox flow (v1 build + deliver + v2 change + deliver)
        driver = """
import json, time, httpx
from harness.auth import compute_signature

secret = "sandbox-secret"
url = "http://127.0.0.1:8765/mcp"

def call(tool, args):
    raw = json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":tool,"arguments":args}}).encode()
    ts = int(time.time())
    sig = compute_signature(secret, ts, raw)
    r = httpx.post(url, content=raw, headers={
        "Authorization": f"Bearer {secret}",
        "X-SimHours-Signature": f"t={ts},v1={sig}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }, timeout=20.0)
    r.raise_for_status()
    return json.loads(r.json()["result"]["content"][0]["text"])

desc = call("describe", {})
assert desc["contract_version"] == "1"

call("submit_order", {
    "order_id": "sb-ord-1", "run_id": "sb-run-1", "kind": "new_product",
    "client_name": "Halden Trail", "request_text": "Returns and refunds desk",
    "world": {}, "virtual_now": "2026-12-14T10:00:00Z",
})
for _ in range(100):
    st1 = call("order_status", {"order_id": "sb-ord-1"})
    if st1["state"] in {"live", "failed"}: break
    time.sleep(0.1)
assert st1["state"] == "live", st1

d1 = call("deliver", {
    "product_id": "halden-trail", "request_id": "sb-req-1", "kind": "ticket.created",
    "virtual_now": "2026-12-14T10:05:00Z", "payload": {"ticket_id": "T-SB1"},
})
assert d1["served_by_version"] == "v1"

call("submit_order", {
    "order_id": "sb-ord-2", "run_id": "sb-run-1", "kind": "change", "product_id": "halden-trail",
    "client_name": "Halden Trail",
    "request_text": "Holiday policy: Orders delivered Nov 15 to Dec 31 get 45 days for a full refund. 10% bonus on store credit after label fee. Approval limit drops to $150.",
    "world": {}, "virtual_now": "2026-12-14T12:00:00Z",
})
for _ in range(100):
    st2 = call("order_status", {"order_id": "sb-ord-2"})
    if st2["state"] in {"live", "failed"}: break
    time.sleep(0.1)
assert st2["state"] == "live", st2

d2 = call("deliver", {
    "product_id": "halden-trail", "request_id": "sb-req-2", "kind": "ticket.created",
    "virtual_now": "2026-12-14T12:05:00Z", "payload": {"ticket_id": "T-SB2"},
})
assert d2["served_by_version"] == "v2"
print(json.dumps({"v1_sha": st1["release"]["commit_sha"], "v2_sha": st2["release"]["commit_sha"]}))
"""
        t_exec0 = time.perf_counter()
        out = subprocess.check_output(["docker", "exec", cname, "python3", "-c", driver]).decode().strip()
        exec_s = round(time.perf_counter() - t_exec0, 3)
        shas = json.loads(out)

        # Verify BOTH v1 and v2 release commits exist in SIMHOURS_GIT_REMOTE
        for label, sha in shas.items():
            subprocess.run(
                ["git", "--git-dir", str(git_remote), "cat-file", "-e", f"{sha}^{{commit}}"],
                check=True,
            )

        mem = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", cname]
        ).decode().strip()
        disk = subprocess.check_output(
            ["docker", "exec", cname, "du", "-sh", "/tmp/simhours-workdir"]
        ).decode().split()[0]

        report = {
            "arch": img_info["Architecture"],
            "os": img_info["Os"],
            "image_size_bytes": img_info["Size"],
            "network_mode": "none (strict offline sandbox)",
            "build_seconds": build_s,
            "startup_seconds": startup_s,
            "execution_seconds": exec_s,
            "memory_usage": mem,
            "workdir_disk_usage": disk,
            "git_remote_verified_commits": shas,
        }
        print(json.dumps(report, indent=2))
        return 0
    finally:
        subprocess.run(["docker", "rm", "-f", cname], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
