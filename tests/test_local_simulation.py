import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_local_simulation import run_local_simulation


def test_local_40_ticket_simulation(tmp_path: Path):
    report = run_local_simulation(tmp_path)
    assert report["label"] == "LOCAL_SIMULATION_SYNTHETIC"
    assert report["tickets_total"] == 40
    assert report["deliveries_served"] == 46
    assert report["v1_ticket_deliveries"] == 20
    assert report["v2_ticket_deliveries"] == 20
    assert report["ledger_entries"] == 10  # 5 stages x 2 releases
    assert len(report["releases"]) == 2
