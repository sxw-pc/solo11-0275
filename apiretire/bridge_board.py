"""Execute real local endpoint exchanges against a finite receiving board."""
from copy import deepcopy

from .store import rows


def endpoint_open(db, version, at):
    routes = rows(db, "SELECT starts,ends FROM route_windows WHERE version_id=? AND status='active'", (version,))
    return any(route["starts"] <= at < route["ends"] for route in routes)


def fail(code, state, accepted):
    return {"decision":code,"remaining":state,"accepted":accepted}


def shape(batch):
    if len({op["id"] for op in batch}) != len(batch):
        raise ValueError("duplicated source operation")
    if any(op["op"] not in {"claim", "release", "mark"} for op in batch):
        raise ValueError("invalid source request")
    claims = {op["id"]:op for op in batch if op["op"]=="claim"}
    releases = {op["id"]:op for op in batch if op["op"]=="release"}
    marks = [op["id"] for op in batch if op["op"]=="mark"]
    if len({op["name"] for op in claims.values()}) != len(claims):
        raise ValueError("duplicate logical claim")
    if len({op["holder"] for op in releases.values()}) != len(releases):
        raise ValueError("duplicate logical release")
    return claims,releases,marks


def solid(db, board, batch, pairs, required_versions):
    old = deepcopy(board["slots"])
    if not endpoint_open(db, board["version"], board["at"]):
        return fail("route_closed",old,[])
    claims,releases,marks=shape(batch)
    locations = {state["holder"]:key for key,state in old.items() if state["holder"]}
    used_claims,used_releases=set(),set()
    candidate,physical=deepcopy(old),[]
    for claim, release in pairs:
        if claim not in claims or release not in releases or claim in used_claims or release in used_releases:
            return fail("unmatched_exchange",old,[])
        given, taken = releases[release], claims[claim]
        slot=locations.get(given["holder"])
        if not slot or given["epoch"] != old[slot]["epoch"] or slot not in taken["slots"]:
            return fail("exchange_denied",old,[])
        candidate[slot]["holder"]=taken["name"]
        candidate[slot]["epoch"]+=1
        physical.append({"slot":slot,"released":given["holder"],"new":taken["name"],"epoch":candidate[slot]["epoch"]})
        used_claims.add(claim)
        used_releases.add(release)
    if used_claims != set(claims):
        return fail("unmatched_exchange",old,[])
    for key in releases.keys()-used_releases:
        given=releases[key];slot=locations.get(given["holder"])
        if not slot or given["epoch"] != old[slot]["epoch"]:
            return fail("release_denied",old,[])
        candidate[slot]["holder"]=None
        candidate[slot]["epoch"]+=1
    for group in required_versions:
        readers = {state["feed"] for state in candidate.values() if state["holder"] in group}
        if len(readers) != len(group):
            return {**fail("same_recovery_feed",old,[]),"preview_exchanges":physical}
    return {"decision":"atomic_accepted","remaining":candidate,"accepted":[op["id"] for op in batch],
            "published_marks":marks,"exchanges":physical}


def prefix(db,board,batch):
    state=deepcopy(board["slots"])
    if not endpoint_open(db,board["version"],board["at"]):
        return fail("route_closed",state,[])
    shape(batch)
    accepted, marks = [], []
    for op in batch:
        if op["op"]=="claim":
            slot=next((key for key in op["slots"] if state[key]["holder"] is None),None)
            if slot is None:
                return {**fail("prefix_accepted",state,accepted),"blocked":op["id"],"published_marks":marks}
            state[slot]["holder"]=op["name"]
            state[slot]["epoch"]+=1
        elif op["op"]=="release":
            slot=next((key for key,current in state.items() if current["holder"]==op["holder"]
                       and current["epoch"]==op["epoch"]),None)
            if slot is None:
                return {**fail("prefix_accepted",state,accepted),"blocked":op["id"],"published_marks":marks}
            state[slot]["holder"]=None
            state[slot]["epoch"]+=1
        else:
            marks.append(op["id"])
        accepted.append(op["id"])
    return {**fail("prefix_accepted",state,accepted),"published_marks":marks}
