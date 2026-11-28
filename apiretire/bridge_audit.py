"""Assert the actual receipt paths for one receiving-board input."""
import json

from .bridge_board import shape
from .bridge_probe import BATCH, BOARD, HAND_FILLED, probe


def audit():
    claims, releases, marks = shape(BATCH)
    batch_ids = [op["id"] for op in BATCH]
    claim_ids = sorted(claims)
    assert batch_ids == ["m", "cx", "cy", "ra", "rb", "rc"]
    assert claim_ids == ["cx", "cy"]
    assert sorted(releases) == ["ra", "rb", "rc"]
    assert marks == ["m"]

    result = probe()
    assert result["windows_before"] == []
    assert result["before_publish"]["decision"] == "route_closed"
    assert result["publish"]["decision"] == "service_published"
    assert result["windows_after"] == [{"version_id": "v2", "starts": 15, "ends": 100}]
    assert result["outside_route"]["decision"] == "route_closed"

    atomic = result["atomic"]
    assert HAND_FILLED == [["cx", "ra"], ["cy", "rc"]]
    assert [claim for claim, _ in HAND_FILLED] == claim_ids
    assert atomic["decision"] == "atomic_accepted"
    assert atomic["accepted"] == batch_ids
    assert atomic["published_marks"] == ["m"]
    assert atomic["remaining"] == {
        "s0": {"holder": "x", "epoch": 3, "feed": "east"},
        "s1": {"holder": None, "epoch": 6, "feed": "east"},
        "s2": {"holder": "y", "epoch": 8, "feed": "west"},
    }

    prefix = result["prefix"]
    assert prefix["decision"] == "prefix_accepted"
    assert prefix["accepted"] == prefix["published_marks"] == ["m"]
    assert prefix["blocked"] == "cx"
    assert prefix["remaining"] == BOARD["slots"]

    ordinary = result["ordinary"]
    assert ordinary["pairs"] == (("cx", "ra"), ("cy", "rb"))
    assert [claim for claim, _ in ordinary["pairs"]] == claim_ids
    refusal = ordinary["receipt"]
    assert refusal["decision"] == "same_recovery_feed"
    assert refusal["accepted"] == [] and refusal["remaining"] == BOARD["slots"]
    assert [(row["slot"], row["epoch"]) for row in refusal["preview_exchanges"]] == [
        ("s0", 3), ("s1", 6),
    ]
    assert result["omitted_claim"]["decision"] == "unmatched_exchange"
    return {
        "batch_ops": batch_ids,
        "claim_ids": claim_ids,
        "route_before": result["before_publish"]["decision"],
        "route_windows": result["windows_after"],
        "route_at_100": result["outside_route"]["decision"],
        "atomic_pairs": HAND_FILLED,
        "atomic": atomic,
        "prefix": prefix,
        "ordinary": ordinary,
        "omit_cy": result["omitted_claim"]["decision"],
    }


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
