import unittest
from apiretire.callback_audit import audit


class CallbackBoardTests(unittest.TestCase):
    def test_authorized_receipts_and_real_failure(self):
        result = audit()
        self.assertEqual(result["direct"]["receipts"][0]["recipient"], "B")
        self.assertEqual(result["relay"]["receipts"][0]["recipient"], "R")
        self.assertEqual(result["ordinary"]["at"], 10)
        self.assertEqual(result["rebuilt_B"]["at"], 1)
