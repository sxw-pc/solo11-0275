"""Run the full per-request and independently matched synthetic bridge baselines."""
from itertools import permutations

from .bridge_board import shape, solid


def matched(db, board, operations, groups):
    claims,releases,_=shape(operations)
    actual = {state["holder"]:slot for slot,state in board["slots"].items()}
    def allowed(claim, release):
        row = releases[release]
        slot = actual.get(row["holder"])
        return slot in claims[claim]["slots"] and board["slots"][slot]["epoch"]==row["epoch"]
    for choices in permutations(sorted(releases),len(claims)):
        pairs=tuple(zip(claims,choices,strict=True))
        if all(allowed(*pair) for pair in pairs):
            return {"pairs":pairs,"receipt":solid(db,board,operations,pairs,groups)}
    return {"pairs":[],"receipt":{"decision":"no_pairing"}}
