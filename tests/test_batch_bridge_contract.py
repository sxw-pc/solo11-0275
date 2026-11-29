import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from apiretire.batch_bridge import origin_digest
from apiretire.bridge_probe import BATCH, BOARD, DIFFERENT_FEEDS, HAND_FILLED
from apiretire.store import connect, one, replay, run

ROOT = Path(__file__).resolve().parents[1]


def ledger(db):
    """Publish v2 on the real service ledger with the half-open window [15,100)."""
    run(db, "service", {"event_id": "v1", "op": "version", "id": "v1", "service": "metrics", "version": 1})
    run(db, "service", {"event_id": "v2", "op": "version", "id": "v2", "service": "metrics", "version": 2, "replaces": "v1"})
    run(db, "service", {"event_id": "h2", "op": "health", "id": "h2", "version": "v2", "at": 10, "status": "healthy"})
    run(db, "service", {"event_id": "pub2", "op": "publish", "id": "pub2", "version": "v2", "starts": 15, "ends": 100})


class BatchBridgeContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "bridge.sqlite")
        self.db = connect(self.path)
        ledger(self.db)
        self.seq = 0

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def submit(self, kind, receipt, board=None, batch=None, pairs=None, groups=None, auto=False):
        self.seq += 1
        x = {"event_id": f"submit-{self.seq}", "op": "submit", "id": receipt, "kind": kind,
             "board": board or BOARD, "batch": batch or BATCH,
             "groups": DIFFERENT_FEEDS if groups is None else groups}
        if pairs is not None:
            x["pairs"] = pairs
        elif kind == "atomic" and not auto:
            x["pairs"] = HAND_FILLED
        return run(self.db, "bridge", x)

    def resume(self, receipt, board=None, batch=None):
        self.seq += 1
        x = {"event_id": f"resume-{self.seq}", "op": "resume", "id": receipt,
             "board": board or BOARD, "batch": batch or BATCH}
        return run(self.db, "bridge", x)

    def test_atomic_and_prefix_contracts_deliver_slots_and_marks(self):
        atomic = self.submit("atomic", "atomic-1")
        self.assertEqual(atomic["decision"], "atomic_accepted")
        self.assertEqual(atomic["accepted"], ["m", "cx", "cy", "ra", "rb", "rc"])
        self.assertEqual(atomic["published_marks"], ["m"])
        self.assertEqual(atomic["pairs"], [["cx", "ra"], ["cy", "rc"]])
        self.assertEqual(atomic["remaining"], {
            "s0": {"holder": "x", "epoch": 3, "feed": "east"},
            "s1": {"holder": None, "epoch": 6, "feed": "east"},
            "s2": {"holder": "y", "epoch": 8, "feed": "west"}})
        self.assertEqual(atomic["origin"], origin_digest(BATCH))
        kept = one(self.db, "SELECT * FROM bridge_receipts WHERE id='atomic-1'")
        self.assertEqual(json.loads(kept["accepted"]), ["m", "cx", "cy", "ra", "rb", "rc"])
        self.assertEqual(json.loads(kept["marks"]), ["m"])
        self.assertEqual({key: row["epoch"] for key, row in json.loads(kept["remaining"]).items()},
                         {"s0": 3, "s1": 6, "s2": 8})

        prefix = self.submit("prefix", "prefix-1")
        self.assertEqual(prefix["decision"], "prefix_accepted")
        self.assertEqual(prefix["accepted"], ["m"])
        self.assertEqual(prefix["published_marks"], ["m"])
        self.assertEqual(prefix["blocked"], "cx")
        # The three future releases must not take effect at this point.
        self.assertEqual(prefix["remaining"], BOARD["slots"])
        kept = one(self.db, "SELECT * FROM bridge_receipts WHERE id='prefix-1'")
        self.assertEqual(kept["blocked"], "cx")
        self.assertEqual(json.loads(kept["marks"]), ["m"])
        self.assertEqual({key: row["epoch"] for key, row in json.loads(kept["remaining"]).items()},
                         {"s0": 2, "s1": 5, "s2": 7})

    def test_ordinary_bridge_reproduces_same_feed_refusal_and_empty_receipt(self):
        self.submit("prefix", "keep-1")
        got = self.submit("ordinary", "ordinary-1")
        self.assertEqual(got["decision"], "same_recovery_feed")
        self.assertEqual(got["accepted"], [])
        self.assertEqual(got["published_marks"], [])
        self.assertEqual(got["pairs"], [["cx", "ra"], ["cy", "rb"]])
        self.assertEqual([(row["slot"], row["epoch"]) for row in got["preview_exchanges"]],
                         [("s0", 3), ("s1", 6)])
        self.assertEqual(got["remaining"], BOARD["slots"])
        # Refusals keep the old slots and the old receipts.
        self.assertIsNone(one(self.db, "SELECT * FROM bridge_receipts WHERE id='ordinary-1'"))
        kept = one(self.db, "SELECT * FROM bridge_receipts WHERE id='keep-1'")
        self.assertEqual(kept["decision"], "prefix_accepted")
        self.assertEqual(kept["blocked"], "cx")

    def test_unpublished_and_window_end_refuse(self):
        fresh = connect(str(Path(self.tmp.name) / "fresh.sqlite"))
        try:
            run(fresh, "service", {"event_id": "v1", "op": "version", "id": "v1", "service": "metrics", "version": 1})
            run(fresh, "service", {"event_id": "v2", "op": "version", "id": "v2", "service": "metrics", "version": 2, "replaces": "v1"})
            run(fresh, "service", {"event_id": "h2", "op": "health", "id": "h2", "version": "v2", "at": 10, "status": "healthy"})
            got = run(fresh, "bridge", {"event_id": "unpublished", "op": "submit", "id": "r-x",
                                        "kind": "atomic", "board": BOARD, "batch": BATCH,
                                        "groups": DIFFERENT_FEEDS, "pairs": HAND_FILLED})
            self.assertEqual(got["decision"], "route_closed")
            self.assertEqual(got["accepted"], [])
            self.assertEqual(got["remaining"], BOARD["slots"])
        finally:
            fresh.close()
        edge = self.submit("atomic", "edge-100", board={**BOARD, "at": 100})
        self.assertEqual(edge["decision"], "route_closed")
        self.assertEqual(edge["accepted"], [])
        start = self.submit("atomic", "edge-15", board={**BOARD, "at": 15})
        self.assertEqual(start["decision"], "atomic_accepted")

    def test_epoch_drift_returns_old_package_and_cold_resume_verifies(self):
        self.submit("prefix", "p1")
        self.db.close()
        self.db = connect(self.path)

        drifted = deepcopy(BOARD)
        drifted["slots"]["s0"]["epoch"] = 3
        old = self.submit("atomic", "old-package", board=drifted)
        self.assertEqual(old["decision"], "release_denied")
        self.assertEqual(old["release"], "ra")
        self.assertEqual(old["accepted"], [])
        self.assertIsNone(one(self.db, "SELECT * FROM bridge_receipts WHERE id='old-package'"))

        stale = self.resume("p1", board=drifted)
        self.assertEqual(stale["decision"], "stale_board")
        self.assertEqual(stale["origin"], origin_digest(BATCH))
        self.assertEqual(stale["accepted"], ["m"])
        self.assertEqual(stale["published_marks"], ["m"])

        tampered = deepcopy(BATCH)
        tampered[1]["name"] = "intruder"
        self.assertEqual(self.resume("p1", batch=tampered)["decision"], "origin_mismatch")
        self.assertEqual(self.resume("missing")["decision"], "receipt_missing")

        again = self.resume("p1")
        self.assertEqual(again["decision"], "prefix_accepted")
        self.assertEqual(again["accepted"], ["m"])
        self.assertEqual(again["published_marks"], ["m"])
        self.assertEqual(again["blocked"], "cx")
        kept = one(self.db, "SELECT * FROM bridge_receipts WHERE id='p1'")
        self.assertEqual(json.loads(kept["accepted"]), ["m"])
        self.assertEqual(json.loads(kept["marks"]), ["m"])
        self.assertEqual(kept["blocked"], "cx")

    def test_pairing_jointly_handles_overlapping_recovery_groups(self):
        board = {"version": "v2", "at": 35, "slots": {
            "t0": {"holder": "o1", "epoch": 1, "feed": "east"},
            "t1": {"holder": "o2", "epoch": 2, "feed": "east"},
            "t2": {"holder": "o3", "epoch": 3, "feed": "west"}}}
        batch = [
            {"id": "c1", "op": "claim", "name": "x", "slots": ["t0", "t1", "t2"]},
            {"id": "c2", "op": "claim", "name": "y", "slots": ["t0", "t1", "t2"]},
            {"id": "c3", "op": "claim", "name": "z", "slots": ["t0", "t1", "t2"]},
            {"id": "r1", "op": "release", "holder": "o1", "epoch": 1},
            {"id": "r2", "op": "release", "holder": "o2", "epoch": 2},
            {"id": "r3", "op": "release", "holder": "o3", "epoch": 3}]
        got = self.submit("atomic", "overlap", board=board, batch=batch,
                          groups=[["x", "y"], ["y", "z"]], auto=True)
        self.assertEqual(got["decision"], "atomic_accepted")
        self.assertEqual(got["pairs"], [["c1", "r1"], ["c2", "r3"], ["c3", "r2"]])
        self.assertEqual({key: (row["holder"], row["feed"]) for key, row in got["remaining"].items()},
                         {"t0": ("x", "east"), "t1": ("z", "east"), "t2": ("y", "west")})

        auto = self.submit("atomic", "auto-standard", auto=True)
        self.assertEqual(auto["decision"], "atomic_accepted")
        self.assertEqual(auto["pairs"], [["cx", "ra"], ["cy", "rc"]])

        same_feed_board = {"version": "v2", "at": 35, "slots": {
            "t0": {"holder": "o1", "epoch": 1, "feed": "east"},
            "t1": {"holder": "o2", "epoch": 2, "feed": "east"}}}
        same_feed_batch = [
            {"id": "c1", "op": "claim", "name": "x", "slots": ["t0", "t1"]},
            {"id": "c2", "op": "claim", "name": "y", "slots": ["t0", "t1"]},
            {"id": "r1", "op": "release", "holder": "o1", "epoch": 1},
            {"id": "r2", "op": "release", "holder": "o2", "epoch": 2}]
        refused = self.submit("atomic", "no-deliverable", board=same_feed_board,
                              batch=same_feed_batch, groups=[["x", "y"]], auto=True)
        self.assertEqual(refused["decision"], "same_recovery_feed")
        self.assertEqual(refused["accepted"], [])

        no_slot_batch = [
            {"id": "c1", "op": "claim", "name": "x", "slots": []},
            {"id": "r1", "op": "release", "holder": "o1", "epoch": 1}]
        unmatched = self.submit("atomic", "no-matching", board=same_feed_board,
                                batch=no_slot_batch, groups=[], auto=True)
        self.assertEqual(unmatched["decision"], "unmatched_exchange")

    def test_envelope_limits(self):
        big_batch = [{"id": f"op{i}", "op": "mark"} for i in range(25)]
        self.assertEqual(self.submit("prefix", "too-many-ops", batch=big_batch)["decision"],
                         "bridge_rejected")
        big_board = {"version": "v2", "at": 35, "slots": {
            f"s{i}": {"holder": None, "epoch": 0, "feed": "east"} for i in range(11)}}
        self.assertEqual(self.submit("prefix", "too-many-slots", board=big_board)["decision"],
                         "bridge_rejected")

    def test_cli_submits_and_resumes_then_replay_verifies(self):
        self.db.close()
        fixture = ROOT / "fixtures" / "batch-bridge.json"

        def cli(*args):
            ran = subprocess.run([sys.executable, "-B", "-m", "apiretire.batch_bridge",
                                  "--db", self.path, "--fixture", str(fixture), *args],
                                 capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            return json.loads(ran.stdout)

        prefix = cli("--kind", "prefix", "--receipt", "cli-1", "--event", "cli-submit-1")
        self.assertEqual(prefix["decision"], "prefix_accepted")
        self.assertEqual(prefix["accepted"], ["m"])
        self.assertEqual(prefix["blocked"], "cx")

        resumed = cli("--resume", "--receipt", "cli-1", "--event", "cli-resume-1")
        self.assertEqual(resumed["decision"], "prefix_accepted")
        self.assertEqual(resumed["accepted"], ["m"])
        self.assertEqual(resumed["published_marks"], ["m"])
        self.assertEqual(resumed["blocked"], "cx")

        atomic = cli("--kind", "atomic", "--receipt", "cli-2", "--event", "cli-submit-2")
        self.assertEqual(atomic["decision"], "atomic_accepted")
        self.assertEqual(atomic["accepted"], ["m", "cx", "cy", "ra", "rb", "rc"])
        self.assertEqual(atomic["pairs"], [["cx", "ra"], ["cy", "rc"]])

        self.assertTrue(replay(self.path)["verified"])


if __name__ == "__main__":
    unittest.main()
