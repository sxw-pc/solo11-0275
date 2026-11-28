from unittest import TestCase

from apiretire.observed_history_audit import audit


class ObservedHistoryTest(TestCase):
    def test_actual_snapshot_and_progressive_read(self):
        audit()
