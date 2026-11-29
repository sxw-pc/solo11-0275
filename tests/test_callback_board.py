import json
import tempfile
import unittest
from pathlib import Path

from apiretire.callback_audit import audit
from apiretire.callback_board import cold_check, execute, plan, seed
from apiretire.store import connect, rows, run

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "fixtures" / "callback-board.json").read_text(encoding="utf-8"))

DIRECT_TAPE = ["+A", "+B", ".", "d", "e", "b", "c", "-", "a", "-"]
RELAY_TAPE = [".", "d", "+A", "+B", "e", "b", "c", "-", "a", "-"]
ORDINARY_TAPE = ["+B", "d", ".", "e", ".", "c", "b", "+A", "a", "-", "-"]


def fresh_db():
    db = connect(":memory:")
    seed(db, FIXTURE)
    return db


def as_tuples(receipts):
    return [[r["job"], r["recipient"], r["at"], r["value"]] for r in receipts]


class CallbackBoardTests(unittest.TestCase):
    def test_authorized_receipts_and_real_failure(self):
        result = audit()
        self.assertEqual(result["direct"]["receipts"][0]["recipient"], "B")
        self.assertEqual(result["relay"]["receipts"][0]["recipient"], "R")
        self.assertEqual(result["ordinary"]["at"], 10)
        self.assertEqual(result["rebuilt_B"]["at"], 1)

    # Acceptance 1: auto-taping reproduces the signed direct / relay receipts.
    def test_auto_tape_matches_signatures(self):
        db = fresh_db()
        try:
            direct = execute(db, FIXTURE, "direct")
            self.assertEqual(direct["decision"], "callbacks_closed")
            self.assertTrue(direct["verified"] and direct["identity_preserved"])
            self.assertEqual(direct["tape"], DIRECT_TAPE)
            self.assertEqual(as_tuples(direct["receipts"]), [
                ["d", "B", 3, 32], ["e", "B", 4, 58], ["b", "B", 5, 17],
                ["c", "B", 6, 86], ["a", "A", 8, 41],
            ])
            relay = execute(db, FIXTURE, "relay")
            self.assertEqual(relay["tape"], RELAY_TAPE)
            self.assertTrue(relay["verified"])
            recipients = {r["job"]: r["recipient"] for r in relay["receipts"]}
            self.assertEqual(recipients["d"], "R")
            self.assertEqual(as_tuples(relay["receipts"])[0], ["d", "R", 1, 32])
        finally:
            db.close()

    # Acceptance 2: the ordinary full tape fails exactly at tick 10, +1 tick signs.
    def test_ordinary_true_failure_and_extra_tick(self):
        db = fresh_db()
        try:
            bad = cold_check(db, FIXTURE, FIXTURE["authorizations"]["direct"], ORDINARY_TAPE)
            self.assertEqual(bad["decision"], "frame_window_closed")
            self.assertEqual(bad["at"], 10)
            self.assertEqual(bad["stack"], ["R", "B"])
            self.assertEqual(bad["pending"], [])
            self.assertEqual(len(bad["receipts"]), 5)
            self.assertEqual(plan(FIXTURE, FIXTURE["authorizations"]["direct"], None)["tape"],
                             DIRECT_TAPE)
            self.assertEqual(cold_check(db, FIXTURE, FIXTURE["authorizations"]["direct"],
                                        ORDINARY_TAPE[:-1])["decision"], "not_closed")
            long = cold_check(db, {**FIXTURE, "horizon": 11},
                              FIXTURE["authorizations"]["direct"], ORDINARY_TAPE)
            self.assertEqual(long["decision"], "callbacks_closed")
            self.assertEqual(long["used_frames"], 11)
            self.assertTrue(long["verified"])
        finally:
            db.close()

    # Acceptance 3: changing a receiver's UID invalidates its claim: zero callbacks.
    def test_rebuilt_receiver_yields_zero_callbacks(self):
        db = fresh_db()
        try:
            self.assertEqual(run(db, "consumer", {"event_id": "rebuild-B", "op": "register",
                                                  "id": "B", "uid": "u-B-next",
                                                  "service": "worker"})["decision"],
                             "consumer_registered")
            before = rows(db, "SELECT * FROM events")
            direct = execute(db, FIXTURE, "direct")
            relay = execute(db, FIXTURE, "relay")
            after = rows(db, "SELECT * FROM events")
            self.assertEqual(direct["decision"], "receiver_unavailable")
            self.assertEqual(direct["receipts"], [])
            self.assertEqual(relay["decision"], "receiver_unavailable")
            self.assertEqual(relay["receipts"], [])
            self.assertTrue(direct["identity_preserved"])
            self.assertEqual(before, after)
            self.assertEqual(cold_check(db, FIXTURE, FIXTURE["authorizations"]["direct"],
                                        DIRECT_TAPE)["decision"], "receiver_unavailable")
        finally:
            db.close()

    # Acceptance 4: refused/retried orders never produce partial or duplicate deliveries.
    def test_refusal_and_retry_are_atomic(self):
        db = fresh_db()
        try:
            impossible = {**FIXTURE,
                          "jobs": {**FIXTURE["jobs"],
                                   "a": {"ready": 9, "expires": 9, "value": 41}}}
            refused = execute(db, impossible, FIXTURE["authorizations"]["direct"], "blocked")
            self.assertEqual(refused["receipts"], [])
            self.assertFalse(refused["verified"])
            self.assertTrue(refused["identity_preserved"])
            missing = {k: v for k, v in FIXTURE["authorizations"]["direct"].items() if k != "a"}
            unauth = execute(db, FIXTURE, missing, "unauth")
            self.assertEqual(unauth["decision"], "unauthorized_result")
            self.assertEqual(unauth["receipts"], [])
            before = rows(db, "SELECT * FROM events")
            for _ in range(3):
                signed = execute(db, FIXTURE, "direct")
                self.assertEqual(signed["decision"], "callbacks_closed")
                self.assertEqual(len(signed["receipts"]), 5)
                self.assertEqual([r["job"] for r in signed["receipts"]], ["d", "e", "b", "c", "a"])
            self.assertEqual(before, rows(db, "SELECT * FROM events"))
        finally:
            db.close()

    # Acceptance 5: the original CLI and full unittest suite still pass (see suite).
    def test_planner_limits_and_windows(self):
        db = fresh_db()
        try:
            many = {**FIXTURE, "jobs": {f"j{i}": {"ready": 0, "expires": 5, "value": i}
                                        for i in range(13)}}
            self.assertEqual(plan(many, {}, None)["decision"], "too_many_results")
            late = {**FIXTURE, "jobs": {**FIXTURE["jobs"], "a": {"ready": 9, "expires": 9, "value": 41}}}
            self.assertNotEqual(plan(late, FIXTURE["authorizations"]["direct"], None)["decision"],
                                "planned")
            self.assertEqual(cold_check(db, FIXTURE, FIXTURE["authorizations"]["direct"],
                                        DIRECT_TAPE)["verified"], True)
        finally:
            db.close()

    def test_cli_initializes_and_signs(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "state.sqlite")
            import io
            import contextlib
            from apiretire.callback_board import main

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["--db", db_path, "--ticket", "relay", "--init"])
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["decision"], "callbacks_closed")
            self.assertTrue(payload["verified"])
            self.assertEqual(payload["tape"], RELAY_TAPE)


if __name__ == "__main__":
    unittest.main()
