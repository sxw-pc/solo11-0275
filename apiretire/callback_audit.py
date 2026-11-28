"""Send named tapes and verify the real receiving contexts and native UID control."""
import json
from pathlib import Path

from .callback_board import claim, earliest, play
from .store import connect, run

DIRECT = ["+A", "+B", "d", "e", ".", "b", "c", "-", "a", "-"]
RELAY = [".", "d", "+A", "+B", "e", "b", "c", "-", "a", "-"]


def audit():
    fixture = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "callback-board.json").read_text())
    permit = fixture["authorizations"]
    db = connect(":memory:")
    try:
        run(db,"service",{"event_id":"v2", "op":"version", "id":"v2", "service":"worker", "version":2})
        for name in fixture["receivers"]:
            reg = {"event_id":"reg-"+name, "op":"register", "id":name, "uid":"u-"+name, "service":"worker"}
            assert run(db,"consumer",reg)["decision"] == "consumer_registered"
            proof = {"event_id":"claim-"+name, "op":"claim", "id":"claim-"+name, "consumer":name,
                     "uid":"u-"+name, "version":"v2", "generation":1, "at":0}
            assert run(db,"consumer",proof)["decision"] == "capability_claimed"
        straight = play(db, fixture, permit["direct"], DIRECT)
        assert straight["decision"] == "callbacks_closed" and straight["used_frames"] == 10
        assert [[r["job"],r["recipient"],r["at"],r["value"]] for r in straight["receipts"]] == [
            ["d","B",2,32], ["e","B",3,58], ["b","B",5,17], ["c","B",6,86], ["a","A",8,41],
        ]
        relay = play(db, fixture, permit["relay"], RELAY)
        assert relay["decision"] == "callbacks_closed" and relay["used_frames"] == 10
        assert [[r["job"],r["recipient"],r["at"],r["value"]] for r in relay["receipts"]] == [
            ["d","R",1,32], ["e","B",4,58], ["b","B",5,17], ["c","B",6,86], ["a","A",8,41],
        ]
        baseline = earliest(fixture, permit["direct"])
        assert baseline == ["+B","d",".","e",".","c","b","+A","a","-","-"]
        bad = play(db, fixture, permit["direct"], baseline)
        assert bad["decision"] == "frame_window_closed" and bad["at"] == 10 and bad["stack"] == ["R","B"]
        assert bad["pending"] == [] and len(bad["receipts"]) == 5
        assert play(db, fixture, permit["direct"], baseline[:-1])["decision"] == "not_closed"
        long = play(db, {**fixture,"horizon":11}, permit["direct"], baseline)
        assert long["decision"] == "callbacks_closed" and long["used_frames"] == 11
        assert claim(db,"B")["id"] == "claim-B"
        assert run(db,"consumer",{"event_id":"rebuild-B", "op":"register", "id":"B", "uid":"u-B-next", "service":"worker"})["decision"] == "consumer_registered"
        assert claim(db,"B") is None
        replaced = play(db, fixture, permit["direct"], DIRECT)
        assert replaced == {"decision":"receiver_unavailable", "at":1, "name":"B", "receipts":[]}
        return {"direct":{"tape":DIRECT,**straight}, "relay":{"tape":RELAY,**relay},
                "ordinary":{"tape":baseline,**bad}, "ordinary_extra_tick":long, "rebuilt_B":replaced}
    finally:
        db.close()


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
