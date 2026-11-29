"""Execute callback frames on the synthetic desk's real receiving stack.

The board itself (:func:`play`) is a pure interpreter: it never mutates the
event ledger, so a tape can be replayed cold at any time.  On top of it this
module provides an automatic taper (:func:`plan`/:func:`execute`) that turns a
signed work order (one authorization ticket) into the shortest legal frame
tape and only issues a receipt when the real board reports ``callbacks_closed``.
"""
import argparse
import copy
import json
from pathlib import Path

from .store import connect, one

#: A ticket may carry at most this many results.
MAX_RESULTS = 12
#: No generated tape may be longer than this many frames.
MAX_FRAMES = 36


def claim(db, name):
    return one(db, "SELECT id FROM capability_claims WHERE consumer=? AND version_id='v2' AND status='active' ORDER BY generation DESC LIMIT 1", (name,))


def claim_row(db, name):
    """Full active v2 capability row, used to preserve receiving identity."""
    return one(db, "SELECT * FROM capability_claims WHERE consumer=? AND version_id='v2' AND status='active' ORDER BY generation DESC LIMIT 1", (name,))


def _authorized(authorization, job):
    value = authorization.get(job)
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _permitted(permits, name):
    if permits is None:
        # Standalone planning: every configured receiver is considered capable.
        return True
    if isinstance(permits, dict):
        return bool(permits.get(name))
    return name in permits


def play(db, fixture, authorization, frames, permits=None):
    stack, delivered = ["R"], {}
    horizon = fixture["horizon"]
    jobs = fixture["jobs"]
    if permits is None:
        permits = {name: claim(db, name) for name in fixture["receivers"]}
    for tick, frame in enumerate(frames):
        if tick >= horizon:
            return {"decision":"frame_window_closed", "at":tick, "pending":sorted(set(jobs)-set(delivered)),
                    "receipts":list(delivered.values()), "stack":stack}
        if frame == ".":
            continue
        if frame.startswith("+"):
            dest = frame[1:]
            if not _permitted(permits, dest):
                return {"decision":"receiver_unavailable", "at":tick, "name":dest, "receipts":list(delivered.values())}
            if dest in stack or len(stack) >= fixture["depth"]:
                return {"decision":"context_overflow", "at":tick}
            stack.append(dest)
        elif frame == "-":
            if len(stack) == 1:
                return {"decision":"root_cannot_close", "at":tick}
            stack.pop()
        else:
            job = jobs[frame]
            who = stack[-1]
            if who not in _authorized(authorization, frame) or frame in delivered or not job["ready"] <= tick <= job["expires"]:
                return {"decision":"callback_denied", "at":tick, "job":frame, "recipient":who}
            delivered[frame] = {"job":frame, "recipient":who, "at":tick, "value":job["value"]}
    receipts = list(delivered.values())
    if len(stack) != 1 or set(delivered) != set(jobs):
        return {"decision":"not_closed", "stack":stack, "receipts":receipts,
                "pending":sorted(set(jobs)-set(delivered))}
    return {"decision":"callbacks_closed", "receipts":receipts, "used_frames":len(frames), "stack":stack}


def travel(stack, target, depth):
    if target in stack:
        return ["-"] * (len(stack)-1-stack.index(target))
    return (["-"] if len(stack) == depth else []) + ["+"+target]


def earliest(fixture, authorization):
    """Plan each next callback at its earliest attainable tick and then close the desk."""
    frames, stack = [], ["R"]
    jobs, depth = fixture["jobs"], fixture["depth"]
    pending = set(jobs)
    while pending:
        choices = []
        for key in pending:
            job = jobs[key]
            for recipient in authorization[key]:
                path = travel(stack, recipient, depth)
                tick = max(len(frames)+len(path), job["ready"])
                if tick <= job["expires"]:
                    choices.append((tick, job["expires"], key, recipient, path))
        if not choices:
            break
        tick, _, key, _, path = min(choices)
        for frame in path:
            if frame == "-":
                stack.pop()
            else:
                stack.append(frame[1:])
        frames.extend(path)
        frames.extend(["."] * (tick-len(frames)))
        frames.append(key)
        pending.remove(key)
    return frames + ["-"] * (len(stack)-1)


# ---------------------------------------------------------------------------
# Automatic taping
# ---------------------------------------------------------------------------

def _precheck(fixture, authorization, permits):
    """Validate capability, originals, windows and permissions before planning."""
    jobs = fixture.get("jobs", {})
    receivers = list(fixture.get("receivers", []))
    if len(jobs) > MAX_RESULTS:
        return {"decision": "too_many_results", "count": len(jobs), "limit": MAX_RESULTS, "pending": sorted(jobs)}
    for key, job in jobs.items():
        if "value" not in job or "ready" not in job or "expires" not in job:
            return {"decision": "invalid_result", "job": key, "pending": sorted(jobs)}
        if job["ready"] > job["expires"]:
            return {"decision": "invalid_result", "job": key, "pending": sorted(jobs)}
    for key in jobs:
        recipients = _authorized(authorization, key)
        if not recipients or not any(r == "R" or r in receivers for r in recipients):
            return {"decision": "unauthorized_result", "job": key, "pending": sorted(jobs)}
    for key in jobs:
        live = [r for r in _authorized(authorization, key)
                if r == "R" or (r in receivers and _permitted(permits, r))]
        if not live:
            blocked = [r for r in _authorized(authorization, key)
                       if r in receivers and not _permitted(permits, r)]
            return {"decision": "receiver_unavailable", "job": key,
                    "name": blocked[0] if blocked else None, "pending": sorted(jobs)}
    return None


def _actions(tick, stack, mask, names, index, jobs, authorization, permits, receivers, depth):
    """All legal single-frame transitions from a board state at ``tick``."""
    out = [(".", stack, mask)]
    for receiver in receivers:
        if _permitted(permits, receiver) and receiver not in stack and len(stack) < depth:
            out.append(("+" + receiver, stack + (receiver,), mask))
    if len(stack) > 1:
        out.append(("-", stack[:-1], mask))
    top = stack[-1]
    for key in names:
        bit = 1 << index[key]
        if mask & bit:
            continue
        if top not in _authorized(authorization, key):
            continue
        job = jobs[key]
        if job["ready"] <= tick <= job["expires"]:
            out.append((key, stack, mask | bit))
    return out


def plan(fixture, authorization, permits, max_frames=MAX_FRAMES):
    """Return the shortest legal tape, ties broken by whole-tape lexicographic order.

    The search is exact: the earliest finishing tick is found first, then the
    lexicographically smallest tape among all tapes that finish at that tick.
    This is what makes the first receiver choice account for later release
    times and the closing frames still owed by already-open contexts.
    """
    blocked = _precheck(fixture, authorization, permits)
    if blocked:
        return {**blocked, "tape": [], "receipts": [], "deliveries": [], "verified": False}

    jobs = fixture["jobs"]
    receivers = list(fixture.get("receivers", []))
    depth = int(fixture.get("depth", 3))
    horizon = min(int(fixture.get("horizon", MAX_FRAMES)), int(max_frames))
    names = sorted(jobs)
    index = {key: i for i, key in enumerate(names)}
    full = (1 << len(names)) - 1
    start = (("R",), 0)
    accepting = (("R",), full)

    # Forward reachability: layers[t] is every state reachable at tick t.
    layers = [{start}]
    finish = None
    for tick in range(horizon):
        nxt = set()
        for stack, mask in layers[tick]:
            for _, new_stack, new_mask in _actions(tick, stack, mask, names, index,
                                                   jobs, authorization, permits, receivers, depth):
                nxt.add((new_stack, new_mask))
        layers.append(nxt)
        if accepting in nxt:
            finish = tick + 1
            break
    if finish is None:
        return {"decision": "not_closed", "pending": sorted(jobs), "tape": [],
                "receipts": [], "deliveries": [], "verified": False}
    if finish > max_frames:
        return {"decision": "too_many_frames", "frames": finish, "limit": max_frames,
                "pending": sorted(jobs), "tape": [], "receipts": [], "deliveries": [], "verified": False}

    # Backward viability: good[t] holds states that can still reach the target.
    good = {finish: {accepting}}
    for tick in range(finish - 1, -1, -1):
        states = set()
        for stack, mask in layers[tick]:
            if any((ns, nm) in good[tick + 1]
                   for _, ns, nm in _actions(tick, stack, mask, names, index,
                                             jobs, authorization, permits, receivers, depth)):
                states.add((stack, mask))
        good[tick] = states

    # Greedy lexicographic reconstruction; every chosen prefix stays viable.
    frames, deliveries = [], []
    stack, mask = start
    for tick in range(finish):
        options = [(frame, ns, nm) for frame, ns, nm in
                   _actions(tick, stack, mask, names, index, jobs,
                            authorization, permits, receivers, depth)
                   if (ns, nm) in good[tick + 1]]
        frame, new_stack, new_mask = min(options, key=lambda item: item[0])
        if frame not in (".", "-") and not frame.startswith("+"):
            deliveries.append({"job": frame, "recipient": stack[-1], "at": tick,
                               "value": jobs[frame]["value"]})
        frames.append(frame)
        stack, mask = new_stack, new_mask
    return {"decision": "planned", "tape": frames, "receipts": deliveries,
            "deliveries": deliveries, "finished_at": finish, "used_frames": len(frames),
            "verified": False}


def verify(fixture, authorization, receipts):
    """Check the board's *actual* receipts against the signed order."""
    jobs = fixture["jobs"]
    horizon = min(int(fixture.get("horizon", MAX_FRAMES)), MAX_FRAMES)
    seen = set()
    for receipt in receipts:
        key = receipt.get("job")
        if key in seen or key not in jobs:
            return False
        seen.add(key)
        job = jobs[key]
        if receipt.get("value") != job["value"]:
            return False
        if receipt.get("recipient") not in _authorized(authorization, key):
            return False
        if not job["ready"] <= receipt.get("at", -1) <= job["expires"]:
            return False
        if receipt.get("at", horizon) >= horizon:
            return False
    return seen == set(jobs)


def _preserved(fixture, db):
    """Snapshot the original work items and receiving-claim identities."""
    return {
        "jobs": copy.deepcopy(fixture["jobs"]),
        "claims": {name: claim_row(db, name) for name in fixture["receivers"]},
    }


def _is_authorization_map(value):
    """True when ``value`` is already a ``{job: [recipient, ...]}`` map."""
    return isinstance(value, dict) and \
        not ({"authorization", "authorizations", "name"} & set(value)) and \
        all(isinstance(v, str) or (isinstance(v, (list, tuple)) and
                                   all(isinstance(r, str) for r in v))
            for v in value.values())


def execute(db, fixture, authorization, ticket=None):
    """Plan, run on the real board, and sign only a fully closed receipt.

    ``authorization`` may be the per-job recipient map itself, or the name of a
    ticket in the fixture / a ticket JSON file.  Refusals never return partial
    deliveries, and the event ledger plus the capability claims are left
    byte-for-byte untouched, so retries are safe and never double-deliver.
    """
    if not _is_authorization_map(authorization):
        name, resolved = load_ticket(fixture, authorization)
        if resolved is None:
            return {"decision": "ticket_not_found", "ticket": authorization,
                    "tape": [], "receipts": [], "verified": False,
                    "identity_preserved": True}
        ticket = ticket if ticket is not None else name
        authorization = resolved
    before = _preserved(fixture, db)
    permits = {name: claim(db, name) for name in fixture["receivers"]}
    planned = plan(fixture, authorization, permits)
    base = {"ticket": ticket, "preserved": before}
    if planned["decision"] != "planned":
        return {**base, **{k: planned[k] for k in
                           ("decision", "pending", "tape", "receipts")},
                "verified": False, "identity_preserved": _preserved(fixture, db) == before}

    result = play(db, fixture, authorization, planned["tape"], permits=permits)
    genuine = result.get("decision") == "callbacks_closed"
    receipts = result.get("receipts", [])
    checked = genuine and verify(fixture, authorization, receipts) and \
        result.get("used_frames", MAX_FRAMES + 1) <= min(fixture.get("horizon", MAX_FRAMES), MAX_FRAMES) and \
        result.get("stack") == ["R"]
    after = _preserved(fixture, db)
    closed = {
        "ticket": ticket,
        "tape": planned["tape"],
        "receipts": receipts,
        "used_frames": result.get("used_frames"),
        "finished_at": planned.get("finished_at"),
        "decision": "callbacks_closed",
        "verified": True,
        "identity_preserved": after == before,
        "preserved": before,
    }
    if not checked:
        # A refused execution must not leak a partial success.
        return {**closed, "decision": result.get("decision", "not_closed"),
                "receipts": [], "verified": False, "board": result}
    return closed


def cold_check(db, fixture, authorization, frames):
    """Re-run a tape from the original ledger without planning (cold audit)."""
    permits = {name: claim(db, name) for name in fixture["receivers"]}
    result = play(db, fixture, authorization, frames, permits=permits)
    receipts = result.get("receipts", [])
    result["verified"] = result.get("decision") == "callbacks_closed" and \
        verify(fixture, authorization, receipts) and result.get("stack") == ["R"]
    return result


def load_ticket(fixture, ticket):
    """Resolve a ticket name in the fixture, a JSON ticket file, or a mapping."""
    if isinstance(ticket, dict):
        if "authorization" in ticket:
            return ticket.get("name"), ticket["authorization"]
        if "authorizations" in ticket:
            name = ticket.get("name")
            if name is None and len(ticket["authorizations"]) == 1:
                name = next(iter(ticket["authorizations"]))
            return name, ticket["authorizations"].get(name)
        return ticket.get("name"), {k: v for k, v in ticket.items() if k != "name"}
    if ticket is not None:
        name = str(ticket).strip()
        if name.startswith("{"):
            return load_ticket(fixture, json.loads(name))
        if name in fixture.get("authorizations", {}):
            return name, fixture["authorizations"][name]
        path = Path(name)
        if path.is_file():
            return load_ticket(fixture, json.loads(path.read_text(encoding="utf-8")))
        return None, None
    authorizations = fixture.get("authorizations", {})
    if len(authorizations) == 1:
        name = next(iter(authorizations))
        return name, authorizations[name]
    return None, None


DEFAULT_FIXTURE = str(Path(__file__).resolve().parents[1] / "fixtures" / "callback-board.json")


def parse_tape(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    text = str(value).strip()
    if text.startswith("["):
        return list(json.loads(text))
    return [frame.strip() for frame in text.split(",") if frame.strip()]


def load_fixture(spec):
    """Load results from a fixture path, JSON text, or a mapping.

    A bare result set (a list, or a mapping of jobs that omits board settings)
    is completed with the desk metadata from the packaged fixture.
    """
    if isinstance(spec, dict):
        value = spec
    else:
        text = str(spec).strip()
        if text.startswith(("{", "[")):
            value = json.loads(text)
        else:
            value = json.loads(Path(text).read_text(encoding="utf-8"))
    if isinstance(value, list):
        value = {"jobs": value}
    if "jobs" not in value:
        value = {"jobs": value}
    if not {"receivers", "depth", "horizon"} <= set(value):
        base = json.loads(Path(DEFAULT_FIXTURE).read_text(encoding="utf-8"))
        for field in ("receivers", "depth", "horizon", "authorizations"):
            if field not in value and field in base:
                value[field] = base[field]
    return value


def seed(db, fixture, version="v2", generation=1, at=0):
    """Provision the original ledger: a v2 service, consumers, and active claims.

    This only *creates* the receiving identity the ticket is checked against;
    it is never called by :func:`execute`, which preserves that identity.
    """
    from .store import run
    number = int(version.lstrip("v")) if version.lstrip("v").isdigit() else 2
    run(db, "service", {"event_id": f"seed:{version}", "op": "version",
                        "id": version, "service": "worker", "version": number})
    for name in fixture["receivers"]:
        run(db, "consumer", {"event_id": f"seed:reg:{name}", "op": "register",
                             "id": name, "uid": f"u-{name}", "service": "worker"})
        run(db, "consumer", {"event_id": f"seed:claim:{name}", "op": "claim",
                             "id": f"claim-{name}", "consumer": name, "uid": f"u-{name}",
                             "version": version, "generation": generation, "at": at})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -B -m apiretire.callback_board",
                                     description="Auto-tape signed callback orders against the local desk.")
    parser.add_argument("--db", default="demo.sqlite", help="original ledger holding capability claims")
    parser.add_argument("--fixture", "--results", dest="fixture", default=DEFAULT_FIXTURE,
                        help="results / board fixture (path or inline JSON)")
    parser.add_argument("--ticket", "--authorization", dest="ticket",
                        help="ticket name, ticket JSON path, or inline ticket JSON")
    parser.add_argument("--tape", help="replay a literal tape (cold check) instead of planning")
    parser.add_argument("--init", action="store_true",
                        help="provision the original ledger (v2 service, consumers, active claims) first")
    args = parser.parse_args(argv)

    fixture = load_fixture(args.fixture)
    name, authorization = load_ticket(fixture, args.ticket)
    if authorization is None:
        parser.error("ticket not found: provide --ticket naming a fixture authorization, "
                     "a ticket JSON file, or inline JSON")

    db = connect(args.db)
    try:
        if args.init:
            seed(db, fixture)
        if args.tape is not None:
            result = cold_check(db, fixture, authorization, parse_tape(args.tape))
            result["ticket"] = name
        else:
            result = execute(db, fixture, authorization, name)
    finally:
        db.close()
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if result.get("decision") != "callbacks_closed" or not result.get("verified"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
