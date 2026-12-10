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

    def test_delayed_uncompleted_dispatch_rescues_current_slot(self):
        for repo, offset in OFFSETS.items():
            first = 450000 + offset
            later = first + 45
            self.assertEqual(decision("workflow_dispatch", "", str(first), repo, later + 1, first - 45),
                             (True, str(later)))
            self.assertFalse(decision("workflow_dispatch", "", str(first), repo, later + 1, first)[0])
            self.assertFalse(decision("workflow_dispatch", "", str(first), repo, later + 1, later)[0])
            self.assertFalse(decision("workflow_dispatch", "", str(first), repo, later + 45, first - 45)[0])
            self.assertFalse(decision("workflow_dispatch", "", str(later + 45), repo, later, -1)[0])
            self.assertFalse(decision("workflow_dispatch", "", str(later + 1), repo, later + 1, -1)[0])
            for bad in ("not-a-slot", "0" + str(later), "-1", "9" * 50):
                self.assertFalse(decision("workflow_dispatch", "", bad, repo, later, -1)[0])
