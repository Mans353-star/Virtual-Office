import unittest
from mintora.router import route_task

class Phase1RoutingTests(unittest.TestCase):
    def test_high_confidence_simple_task_bypasses_manager(self):
        decision = route_task('تطوير تطبيق API', 'بناء API بسيط')
        self.assertEqual(decision.complexity, 'simple')
        self.assertGreaterEqual(decision.confidence, .85)
        self.assertTrue(decision.bypass_manager)
        self.assertEqual(decision.agent_count, 2)

    def test_low_confidence_simple_task_does_not_bypass_manager(self):
        decision = route_task('برمجة', 'تعديل دالة صغيرة')
        self.assertEqual(decision.complexity, 'simple')
        self.assertLess(decision.confidence, .85)
        self.assertFalse(decision.bypass_manager)

    def test_complex_task_uses_full_team_range(self):
        decision = route_task('منصة كاملة', 'تصميم معمارية منصة production مع تكامل وأمن')
        self.assertEqual(decision.complexity, 'complex')
        self.assertEqual(decision.agent_count, 7)

    def test_unclassified_task_escalates(self):
        decision = route_task('طلب غير معروف', 'نص عام بلا مجال محدد')
        self.assertTrue(decision.unclassified)
        self.assertFalse(decision.bypass_manager)

if __name__ == '__main__':
    unittest.main()
