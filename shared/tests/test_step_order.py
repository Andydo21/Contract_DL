import unittest

from shared.step_order import waiting_steps


def flow(*approved):
    """1 intake, 2 legal, 3 finance, 4 manager, 5 contract signing, 6 archive."""
    roles = {1: 4, 2: 4, 3: 6, 4: 5, 5: 11, 6: 4}
    return [(i, i, role, 'APPROVED' if i in approved else 'PENDING', i == 5) for i, role in roles.items()]


class WaitingStepsTests(unittest.TestCase):
    def test_steps_open_in_order_and_reviews_run_in_parallel(self):
        for approved, waiting in [((), {2, 3, 4, 5, 6}), ((1,), {4, 5, 6}), ((1, 3), {4, 5, 6}), ((1, 2, 3), {5, 6}),
                                  ((1, 2, 3, 4), {6}), ((1, 2, 3, 4, 5), set())]:
            with self.subTest(approved=approved):
                self.assertEqual(waiting_steps(flow(*approved), []), waiting)

    def test_a_link_holds_a_review_until_its_prerequisite_is_approved(self):
        self.assertIn(3, waiting_steps(flow(1), [(2, 3)]))
        self.assertNotIn(3, waiting_steps(flow(1, 2), [(2, 3)]))

    def test_a_rejected_step_still_blocks(self):
        steps = [(1, 1, 4, 'REJECTED', False), (2, 2, 4, 'PENDING', False)]
        self.assertEqual(waiting_steps(steps, []), {2})
