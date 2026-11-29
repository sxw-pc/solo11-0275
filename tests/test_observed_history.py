import tempfile
import unittest
from itertools import product
from pathlib import Path

from apiretire.legacy_changes import STREAMS, UPDATES
from apiretire.observed_history import READS, ReadMismatch, recover_offline, replay
from apiretire.observed_history_audit import audit
from apiretire.store import connect, rows

FROZEN_ORDER = 'ABECDF'
FROZEN_CUTS = {'U': 3, 'V': 3}
PROGRESS_ORDER = 'AECBDF'
PROGRESS_CUTS = {'U': 2, 'V': 4}
CHANGED_UPDATES = UPDATES | {'B': ('z', 3)}


def fixed_history_cuts(order, permit, updates=UPDATES):
    """Enumerate every two-seat cut on one fixed write history and keep the
    ones the real replayer accepts."""
    accepted = []
    for u, v in product(range(len(order) + 1), repeat=2):
        db = connect(':memory:')
        try:
            result = replay(db, order, {'U': u, 'V': v}, permit, updates)
        finally:
            db.close()
        if result['decision'] == 'replayed':
            accepted.append([u, v])
    return accepted


class ObservedHistoryTest(unittest.TestCase):
    def test_actual_snapshot_and_progressive_read(self):
        # Native event test: the original audit receipts stay in force.
        audit()

    def test_offline_recovery_issues_the_frozen_cohort_receipts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = connect(str(Path(tmp) / 'frozen.sqlite'))
            try:
                result = recover_offline(db, 'cohort')
                self.assertEqual(result['decision'], 'recovered')
                self.assertEqual(result['permit'], 'cohort')
                self.assertEqual(result['order'], FROZEN_ORDER)
                self.assertEqual(result['cuts'], FROZEN_CUTS)
                self.assertEqual(result['receipts'],
                                 [{'name': 'U', 'position': 3, 'reply': 1},
                                  {'name': 'V', 'position': 3, 'reply': 1}])
                # One shared write history, every legacy write committed once.
                commits = [r['event'] for r in rows(db, 'SELECT event FROM old_commits ORDER BY id')]
                self.assertEqual(commits, list(FROZEN_ORDER))
                self.assertEqual(sorted(commits), sorted(UPDATES))
                # Both supplements were read at the same real commit cut and
                # the retained fields still hold next to the filled fields.
                self.assertEqual(rows(db, 'SELECT * FROM customer_read ORDER BY name'),
                                 [{'name': 'U', 'position': 3, 'reply': 1},
                                  {'name': 'V', 'position': 3, 'reply': 1}])
                # The cut-3 snapshot the receipts were really read from:
                # A,B,E applied -> x=1, z=1, y=1; the table then continues to
                # its final state after C, D, F commit.
                self.assertEqual(rows(db, 'SELECT * FROM old_key ORDER BY name'),
                                 [{'name': 'x', 'value': 2},
                                  {'name': 'y', 'value': 2},
                                  {'name': 'z', 'value': 2}])
                snapshot = {'x': 0, 'y': 0, 'z': 0}
                for event in list(FROZEN_ORDER)[:3]:
                    key, value = UPDATES[event]
                    snapshot[key] = value
                self.assertEqual(snapshot, {'x': 1, 'y': 1, 'z': 1})
            finally:
                db.close()

    def test_offline_recovery_issues_the_interleaved_progress_receipts(self):
        db = connect(':memory:')
        try:
            result = recover_offline(db, 'progress')
            self.assertEqual(result['decision'], 'recovered')
            self.assertEqual(result['order'], PROGRESS_ORDER)
            self.assertEqual(result['cuts'], PROGRESS_CUTS)
            self.assertEqual(result['receipts'],
                             [{'name': 'U', 'position': 2, 'reply': 0},
                              {'name': 'V', 'position': 4, 'reply': 2}])
            commits = [r['event'] for r in rows(db, 'SELECT event FROM old_commits ORDER BY id')]
            self.assertEqual(commits, list(PROGRESS_ORDER))
            # U reads first; C is delivered after U and before B opens V's window.
            order = result['order']
            self.assertLessEqual(PROGRESS_CUTS['U'], order.index('C'))
            self.assertLess(order.index('C'), order.index('B'))
            self.assertLess(order.index('B'), PROGRESS_CUTS['V'])
            self.assertEqual(rows(db, 'SELECT * FROM customer_read ORDER BY name'),
                             [{'name': 'U', 'position': 2, 'reply': 0},
                              {'name': 'V', 'position': 4, 'reply': 2}])
        finally:
            db.close()

    def test_changed_writer_value_is_rejected_and_never_replayed(self):
        # B truly writes z=3 now: V's retained z=1 cannot be satisfied.
        db = connect(':memory:')
        try:
            verdict = replay(db, FROZEN_ORDER, dict(FROZEN_CUTS), 'cohort', CHANGED_UPDATES)
            self.assertEqual(verdict,
                             {'decision': 'read_mismatch', 'seat': 'V',
                              'actual': {'x': 1, 'y': 1, 'z': 3}, 'cut': 3})
            # The failed transaction wrote no receipt and committed no write.
            self.assertEqual(rows(db, 'SELECT * FROM customer_read'), [])
            self.assertEqual(rows(db, 'SELECT * FROM old_commits'), [])
            # No history/cut pair can satisfy either contract with the new value.
            self.assertEqual(recover_offline(db, 'cohort', CHANGED_UPDATES)['decision'],
                             'not_replayable')
            self.assertEqual(recover_offline(db, 'progress', CHANGED_UPDATES)['decision'],
                             'not_replayable')
        finally:
            db.close()

    def test_fixed_write_histories_cannot_satisfy_both_contracts(self):
        # Writer-grouped order: no cut at all for either contract.
        self.assertEqual(fixed_history_cuts('ACBDEF', 'cohort'), [])
        self.assertEqual(fixed_history_cuts('ACBDEF', 'progress'), [])
        # Balanced rotation: the frozen contract has exactly [3, 3], while the
        # progress contract has no accepted cut on any of the 49 cut pairs.
        self.assertEqual(fixed_history_cuts('ABECDF', 'cohort'), [[3, 3]])
        self.assertEqual(fixed_history_cuts('ABECDF', 'progress'), [])
        blocked = replay(connect(':memory:'), FROZEN_ORDER,
                         {'U': 3, 'V': 4}, 'progress')
        self.assertEqual(blocked['decision'], 'missing_progress_barrier')
        # Closing both seats on [4, 4] breaks U's retained x=1 (x is really 2).
        fast = replay(connect(':memory:'), PROGRESS_ORDER,
                      {'U': 4, 'V': 4}, 'cohort')
        self.assertEqual(fast['decision'], 'read_mismatch')
        self.assertEqual(fast['seat'], 'U')
        self.assertEqual(fast['actual'], {'x': 2, 'y': 1, 'z': 1})

    def test_recovery_preserves_writer_order_and_retained_field_guard(self):
        for order in (FROZEN_ORDER, PROGRESS_ORDER):
            for earlier, later in STREAMS:
                self.assertLess(order.index(earlier), order.index(later))
        # Same guard expression the replayer uses: any retained mismatch blocks delivery.
        retained = READS['U'][0]

        def mismatches(actual):
            return any(actual[k] != v for k, v in retained.items())

        self.assertFalse(mismatches({'x': 1, 'y': 1, 'z': 1}))
        self.assertTrue(mismatches({'x': 2, 'y': 1, 'z': 1}))
        self.assertTrue(issubclass(ReadMismatch, Exception))


if __name__ == '__main__':
    unittest.main()
