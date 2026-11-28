"""Execute callback frames on the synthetic desk's real receiving stack."""
from .store import one


def claim(db, name):
    return one(db, "SELECT id FROM capability_claims WHERE consumer=? AND version_id='v2' AND status='active' ORDER BY generation DESC LIMIT 1", (name,))


def play(db, fixture, authorization, frames):
    stack, delivered = ["R"], {}
    horizon = fixture["horizon"]
    jobs = fixture["jobs"]
    permits = {name: claim(db, name) for name in fixture["receivers"]}
    for tick, frame in enumerate(frames):
        if tick >= horizon:
            return {"decision":"frame_window_closed", "at":tick, "pending":sorted(set(jobs)-set(delivered)),
                    "receipts":list(delivered.values()), "stack":stack}
        if frame == ".":
            continue
        if frame.startswith("+"):
            dest = frame[1:]
            if not permits.get(dest):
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
            if who not in authorization[frame] or frame in delivered or not job["ready"] <= tick <= job["expires"]:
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
