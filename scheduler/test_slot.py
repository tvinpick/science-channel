import unittest
from scheduler.slot import decision, OFFSETS

class TimerTests(unittest.TestCase):
    def test_external_then_native_and_stale_retry(self):
        for repo, offset in OFFSETS.items():
            first = 450000 + offset
            for event, slot in [("schedule", ""), ("workflow_dispatch", str(first))]:
                self.assertEqual(decision(event, "", slot, repo, first + 12, -1), (True, str(first)))
                self.assertFalse(decision(event, "", slot, repo, first + 12, first)[0])
            self.assertFalse(decision("workflow_dispatch", "", str(first), repo, first + 45, first)[0])
            self.assertTrue(decision("schedule", "", "", repo, first + 45, first)[0])
            for event, cron in [("schedule", "30 5 * * *"), ("workflow_dispatch", ""), ("push", "")]:
                self.assertEqual(decision(event, cron, "", repo, first, first), (True, ""))
