"""Rehearse the real original service and independent replacement adapter routes."""
import json
from .bridge_board import prefix, solid
from .bridge_control import matched
from .store import connect, rows, run

BOARD = {"version":"v2", "at":35, "slots": {
    "s0":{"holder":"old-a","epoch":2,"feed":"east"},
    "s1":{"holder":"old-b","epoch":5,"feed":"east"},
    "s2":{"holder":"old-c","epoch":7,"feed":"west"},
}}
BATCH = [
    {"id":"m","op":"mark"},
    {"id":"cx","op":"claim","name":"x","slots":["s0","s1","s2"]},
    {"id":"cy","op":"claim","name":"y","slots":["s1","s2"]},
    {"id":"ra","op":"release","holder":"old-a","epoch":2},
    {"id":"rb","op":"release","holder":"old-b","epoch":5},
    {"id":"rc","op":"release","holder":"old-c","epoch":7},
]
DIFFERENT_FEEDS = [["x","y"]]
HAND_FILLED = [["cx","ra"],["cy","rc"]]

def probe():
    db=connect(":memory:")
    try:
        run(db,"service",{"event_id":"v1","op":"version","id":"v1","service":"metrics","version":1})
        run(db,"service",{"event_id":"v2","op":"version","id":"v2","service":"metrics","version":2,"replaces":"v1"})
        run(db,"service",{"event_id":"h2","op":"health","id":"h2","version":"v2","at":10,"status":"healthy"})
        before_windows=rows(db,"SELECT version_id,starts,ends FROM route_windows ORDER BY id")
        board,ops,groups=BOARD,BATCH,DIFFERENT_FEEDS
        before=solid(db,board,ops,HAND_FILLED,groups)
        published=run(db,"service",{"event_id":"pub2","op":"publish","id":"pub2","version":"v2","starts":15,"ends":100})
        after_windows=rows(db,"SELECT version_id,starts,ends FROM route_windows ORDER BY id")
        correct=solid(db,board,ops,HAND_FILLED,groups)
        ordinary=matched(db,board,ops,groups)
        prefix_result=prefix(db,board,ops)
        shifted={**board,"at":100}
        return {"input":{"board":BOARD,"batch":BATCH},"windows_before":before_windows,"windows_after":after_windows,"before_publish":before,"publish":published,"atomic":correct,"prefix":prefix_result,
                "ordinary":ordinary,"omitted_claim":solid(db,board,ops,HAND_FILLED[:1],groups),"outside_route":solid(db,shifted,ops,HAND_FILLED,groups)}
    finally:
        db.close()

if __name__=="__main__":
    print(json.dumps(probe(),sort_keys=True))
