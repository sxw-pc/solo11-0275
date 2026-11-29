"""Bridge still-used synthetic batch writes onto the replacement endpoint.

Reads the published route ledger, the original batch, the receiving board
and the client slip; builds the input package for the existing receivers
(bridge_board.solid for whole-batch atomic slips, bridge_board.prefix for
in-order slips) and persists resumable receipts.

Envelope: at most 24 original operations and 10 board slots; several
recovery groups may overlap. When the atomic slip does not name the exchange
package, the bridge jointly searches the overlapping recovery groups for the
first package (lexicographic exchange sequence) the whole group can deliver.

Persisted receipts keep the original identity (digest of the original
batch), the actually issued original operation ids and marks, and the real
slot epochs. A cold resume re-verifies the original and the epochs, restarts
at the never-issued block point and never re-issues a published mark.

CLI: python -B -m apiretire.batch_bridge --db state.sqlite --fixture
fixtures/batch-bridge.json --kind atomic|ordinary|prefix [--resume]
"""
import argparse
import hashlib
import json
import uuid
from copy import deepcopy
from pathlib import Path

from .bridge_board import endpoint_open, prefix, shape, solid
from .bridge_control import matched
from .store import connect, one, run

SCHEMA = '''
CREATE TABLE IF NOT EXISTS bridge_receipts(id TEXT PRIMARY KEY,origin TEXT,kind TEXT,decision TEXT,accepted TEXT,marks TEXT,blocked TEXT,pairs TEXT,remaining TEXT);
'''
MAX_OPS = 24
MAX_SLOTS = 10
KEEP_DECISIONS = {"atomic_accepted", "prefix_accepted"}


def origin_digest(batch):
    """Stable identity of the original batch document."""
    encoded = json.dumps(batch, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _check_envelope(board, batch):
    if len(batch) > MAX_OPS:
        raise ValueError(f"source batch holds {len(batch)} operations, limit is {MAX_OPS}")
    if len(board["slots"]) > MAX_SLOTS:
        raise ValueError(f"receiving board holds {len(board['slots'])} slots, limit is {MAX_SLOTS}")


def _receipt(receipt_id, kind, origin, pairs, receiver):
    """Normalize a receiver answer into a bridge receipt, keeping the
    original operation ids in client commitment order."""
    out = {"decision": receiver["decision"], "receipt": receipt_id, "kind": kind,
           "origin": origin, "accepted": list(receiver.get("accepted", [])),
           "published_marks": list(receiver.get("published_marks", [])),
           "blocked": receiver.get("blocked"), "pairs": [list(pair) for pair in pairs],
           "remaining": receiver.get("remaining", {})}
    for key in ("exchanges", "preview_exchanges"):
        if key in receiver:
            out[key] = receiver[key]
    return out


def _refusal(receipt_id, kind, origin, decision, board):
    """Refusals keep the old slots; the caller must not persist them over
    any older receipt."""
    return _receipt(receipt_id, kind, origin, (),
                    {"decision": decision, "remaining": deepcopy(board["slots"]), "accepted": []})


def _save(db, receipt):
    db.execute("INSERT OR REPLACE INTO bridge_receipts VALUES(?,?,?,?,?,?,?,?,?)",
               (receipt["receipt"], receipt["origin"], receipt["kind"], receipt["decision"],
                json.dumps(receipt["accepted"], ensure_ascii=False),
                json.dumps(receipt["published_marks"], ensure_ascii=False),
                receipt["blocked"], json.dumps(receipt["pairs"], ensure_ascii=False),
                json.dumps(receipt["remaining"], sort_keys=True, ensure_ascii=False)))


def _load(db, receipt_id):
    row = one(db, "SELECT * FROM bridge_receipts WHERE id=?", (receipt_id,))
    if not row:
        return None
    return {"decision": row["decision"], "receipt": row["id"], "kind": row["kind"],
            "origin": row["origin"], "accepted": json.loads(row["accepted"]),
            "published_marks": json.loads(row["marks"]), "blocked": row["blocked"],
            "pairs": json.loads(row["pairs"]), "remaining": json.loads(row["remaining"])}


def _stale_release(board, releases):
    """Every release must name the real current holder and its epoch."""
    slots = board["slots"]
    locations = {state["holder"]: key for key, state in slots.items() if state["holder"]}
    for op in releases:
        slot = locations.get(op["holder"])
        if slot is None or slots[slot]["epoch"] != op["epoch"]:
            return op["id"]
    return None


def _group_viable(board, pairs, claims, releases, groups):
    """Joint prune over possibly overlapping recovery groups: two assigned
    members of one group already sharing a feed can never deliver."""
    slots = board["slots"]
    locations = {state["holder"]: key for key, state in slots.items() if state["holder"]}
    feed_of = {}
    for claim_id, release_id in pairs:
        slot = locations[releases[release_id]["holder"]]
        feed_of[claims[claim_id]["name"]] = slots[slot]["feed"]
    for group in groups:
        seen = [feed_of[name] for name in group if name in feed_of]
        if len(seen) != len(set(seen)):
            return False
    return True


def _ordered_matchings(board, claims, releases, groups=()):
    """Complete one-to-one claim/release matchings in lexicographic exchange
    order: claims in client commitment order, releases sorted. Recovery
    groups jointly prune branches that can never deliver."""
    slots = board["slots"]
    locations = {state["holder"]: key for key, state in slots.items() if state["holder"]}

    def allowed(claim_id, release_id):
        slot = locations.get(releases[release_id]["holder"])
        return (slot is not None and slot in claims[claim_id]["slots"]
                and slots[slot]["epoch"] == releases[release_id]["epoch"])

    order, choices = list(claims), sorted(releases)
    used, pairs = set(), []

    def rec(index):
        if index == len(order):
            yield tuple(pairs)
            return
        claim_id = order[index]
        for release_id in choices:
            if release_id in used or not allowed(claim_id, release_id):
                continue
            used.add(release_id)
            pairs.append((claim_id, release_id))
            if _group_viable(board, pairs, claims, releases, groups):
                yield from rec(index + 1)
            pairs.pop()
            used.discard(release_id)

    yield from rec(0)


def select_deliverable(db, board, batch, groups):
    """First exchange package (lexicographic exchange sequence) that the
    whole set of overlapping recovery groups can actually deliver."""
    claims, releases, _ = shape(batch)
    for pairs in _ordered_matchings(board, claims, releases, groups):
        receiver = solid(db, board, batch, pairs, groups)
        if receiver["decision"] == "atomic_accepted":
            return pairs, receiver
    complete = any(True for _ in _ordered_matchings(board, claims, releases))
    code = "same_recovery_feed" if complete else "unmatched_exchange"
    return None, {"decision": code}


def submit(db, x):
    """Build the package for the client slip and call the receiver once."""
    board, batch = x["board"], x["batch"]
    kind = x.get("kind", "atomic")
    groups = x.get("groups", [])
    if kind not in ("atomic", "ordinary", "prefix"):
        raise ValueError(f"unknown slip kind {kind!r}")
    _check_envelope(board, batch)
    _, releases, _ = shape(batch)
    origin = origin_digest(batch)
    receipt_id = x["id"]
    kept = _load(db, receipt_id)
    if kept:
        if kept["origin"] == origin and kept["kind"] == kind:
            return kept
        return {"decision": "receipt_conflict", "receipt": receipt_id, "kind": kind, "origin": origin}
    if kind == "prefix":
        receipt = _receipt(receipt_id, kind, origin, (), prefix(db, board, batch))
    else:
        if not endpoint_open(db, board["version"], board["at"]):
            return _refusal(receipt_id, kind, origin, "route_closed", board)
        stale = _stale_release(board, releases.values())
        if stale:
            refusal = _refusal(receipt_id, kind, origin, "release_denied", board)
            refusal["release"] = stale
            return refusal
        if kind == "ordinary":
            found = matched(db, board, batch, groups)
            receiver = found["receipt"]
            if not found["pairs"]:
                receiver = {"decision": receiver["decision"],
                            "remaining": deepcopy(board["slots"]), "accepted": []}
            receipt = _receipt(receipt_id, kind, origin, found["pairs"], receiver)
        else:
            pairs = x.get("pairs")
            if pairs is not None:
                receiver = solid(db, board, batch, [tuple(pair) for pair in pairs], groups)
                receipt = _receipt(receipt_id, kind, origin, pairs, receiver)
            else:
                pairs, receiver = select_deliverable(db, board, batch, groups)
                if pairs is None:
                    return _refusal(receipt_id, kind, origin, receiver["decision"], board)
                receipt = _receipt(receipt_id, kind, origin, pairs, receiver)
    if receipt["decision"] in KEEP_DECISIONS:
        _save(db, receipt)
    return receipt


def resume(db, x):
    """Cold-resume a persisted receipt from its never-issued block point."""
    board, batch = x["board"], x["batch"]
    _check_envelope(board, batch)
    shape(batch)
    origin = origin_digest(batch)
    receipt_id = x["id"]
    kept = _load(db, receipt_id)
    if not kept:
        return {"decision": "receipt_missing", "receipt": receipt_id, "origin": origin}
    if kept["origin"] != origin:
        return {"decision": "origin_mismatch", "receipt": receipt_id, "origin": kept["origin"],
                "accepted": kept["accepted"], "published_marks": kept["published_marks"]}
    issued = set(kept["accepted"])
    marks = set(kept["published_marks"])
    todo = [op for op in batch if op["id"] not in issued]
    todo = [op for op in todo if not (op["op"] == "mark" and op["id"] in marks)]
    if not todo or kept["kind"] != "prefix":
        return kept
    if board["slots"] != kept["remaining"]:
        return {"decision": "stale_board", "receipt": receipt_id, "kind": kept["kind"],
                "origin": kept["origin"], "accepted": kept["accepted"],
                "published_marks": kept["published_marks"], "remaining": kept["remaining"]}
    receiver = prefix(db, board, todo)
    if receiver["decision"] != "prefix_accepted":
        out = _receipt(receipt_id, kept["kind"], kept["origin"], kept["pairs"], receiver)
        out["accepted"] = list(kept["accepted"])
        out["published_marks"] = list(kept["published_marks"])
        return out
    published = list(kept["published_marks"])
    for mark in receiver.get("published_marks", []):
        if mark not in published:
            published.append(mark)
    receipt = {"decision": "prefix_accepted", "receipt": receipt_id, "kind": kept["kind"],
               "origin": kept["origin"], "accepted": kept["accepted"] + receiver["accepted"],
               "published_marks": published, "blocked": receiver.get("blocked"),
               "pairs": kept["pairs"], "remaining": receiver["remaining"]}
    _save(db, receipt)
    return receipt


def handle(db, x):
    try:
        op = x["op"]
        if op == "submit":
            return submit(db, x)
        if op == "resume":
            return resume(db, x)
        return {"decision": "unknown_operation"}
    except (KeyError, ValueError, TypeError) as exc:
        return {"decision": "bridge_rejected", "detail": str(exc)}


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="apiretire.batch_bridge",
        description="Bridge a synthetic batch write onto the replacement endpoint.")
    parser.add_argument("--db", default="bridge.sqlite")
    parser.add_argument("--fixture", required=True,
                        help="JSON file with board, requests, atomic_feed_groups and optional hand_filled")
    parser.add_argument("--kind", choices=["atomic", "ordinary", "prefix"], default="atomic")
    parser.add_argument("--pairs", help="JSON pairs for the atomic slip, or 'auto' for group-aware selection")
    parser.add_argument("--receipt", help="receipt id (defaults to the slip kind)")
    parser.add_argument("--resume", action="store_true",
                        help="cold-resume the receipt from its persisted block point")
    parser.add_argument("--event", help="event id (defaults to a fresh unique id)")
    args = parser.parse_args(argv)
    data = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    board, batch = data["board"], data["requests"]
    groups = data.get("atomic_feed_groups", [])
    receipt_id = args.receipt or args.kind
    if args.resume and not args.receipt:
        parser.error("--resume requires --receipt")
    event_id = args.event or f"{receipt_id}:{uuid.uuid4().hex[:12]}"
    if args.resume:
        x = {"event_id": event_id, "op": "resume", "id": receipt_id, "board": board, "batch": batch}
    else:
        x = {"event_id": event_id, "op": "submit", "id": receipt_id, "kind": args.kind,
             "board": board, "batch": batch, "groups": groups}
        if args.pairs == "auto":
            pass
        elif args.pairs is not None:
            x["pairs"] = json.loads(args.pairs)
        elif args.kind == "atomic" and data.get("hand_filled"):
            x["pairs"] = data["hand_filled"]
    db = connect(args.db)
    try:
        result = run(db, "bridge", x)
    finally:
        db.close()
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return result


if __name__ == "__main__":
    main()
