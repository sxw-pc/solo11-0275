import unittest
from apiretire.bridge_probe import probe


class BatchBridgeTests(unittest.TestCase):
    def test_same_batch_receipts(self):
        result=probe()
        self.assertEqual(result["windows_before"],[])
        self.assertEqual(result["windows_after"],[{"version_id":"v2","starts":15,"ends":100}])
        self.assertEqual(result["before_publish"]["decision"],"route_closed")
        self.assertEqual(result["publish"]["decision"],"service_published")
        self.assertEqual(result["atomic"]["decision"],"atomic_accepted")
        self.assertEqual(result["atomic"]["remaining"]["s2"]["holder"],"y")
        self.assertEqual(result["atomic"]["accepted"],["m","cx","cy","ra","rb","rc"])
        self.assertEqual([row["epoch"] for row in result["atomic"]["exchanges"]],[3,8])
        self.assertEqual(result["ordinary"]["pairs"],(("cx","ra"),("cy","rb")))
        self.assertEqual(result["prefix"]["accepted"],["m"])
        self.assertEqual(result["prefix"]["remaining"]["s2"]["holder"],"old-c")
        self.assertEqual(result["ordinary"]["receipt"]["decision"],"same_recovery_feed")
        self.assertEqual(result["outside_route"]["decision"],"route_closed")

    def test_audit_claim_coverage(self):
        from apiretire.bridge_audit import audit

        result = audit()
        self.assertEqual(result["claim_ids"], ["cx", "cy"])
        self.assertEqual(result["omit_cy"], "unmatched_exchange")
