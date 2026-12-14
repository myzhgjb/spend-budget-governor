"""spend-budget-governor 单元测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import spend_governor as sg


class MoneyTests(unittest.TestCase):
    def test_to_milli(self):
        self.assertEqual(sg.to_milli(1.5), 1500)

    def test_round_trip(self):
        self.assertEqual(sg.to_yuan(sg.to_milli(0.3)), 0.3)

    def test_no_float_error(self):
        self.assertEqual(sg.to_milli(0.1) + sg.to_milli(0.2), sg.to_milli(0.3))


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.gov = sg.SpendGovernor()
        self.gov.set_budget("a", 1.0)

    def test_set_budget(self):
        self.assertEqual(self.gov.budgets["a"].limit_milli, 1000)

    def test_charge_ok(self):
        r = self.gov.charge("a", 0.3)
        self.assertTrue(r.ok)
        self.assertEqual(self.gov.budgets["a"].spent_milli, 300)

    def test_would_exceed(self):
        self.assertTrue(sg.SpendGovernor().would_exceed("nobody", 0.1))

    def test_circuit_break(self):
        self.gov.charge("a", 0.8)
        r = self.gov.charge("a", 0.5)
        self.assertFalse(r.ok)
        self.assertEqual(r.status, sg.SpendStatus.BLOCKED)

    def test_unknown_agent(self):
        r = self.gov.charge("nobody", 0.1)
        self.assertFalse(r.ok)

    def test_pause_resume(self):
        self.assertTrue(self.gov.pause("a"))
        self.assertFalse(self.gov.charge("a", 0.1).ok)
        self.assertTrue(self.gov.resume("a"))
        self.assertTrue(self.gov.charge("a", 0.1).ok)

    def test_near_limit_status(self):
        self.gov.set_budget("b", 1.0, warn_ratio=0.5)
        self.gov.charge("b", 0.6)
        self.assertEqual(self.gov.budgets["b"].status(), sg.SpendStatus.NEAR_LIMIT)

    def test_adjust_budget(self):
        self.gov.charge("a", 0.5)
        self.assertFalse(self.gov.adjust_budget("a", 0.3))  # 低于已花费
        self.assertTrue(self.gov.adjust_budget("a", 2.0))

    def test_affordable_calls(self):
        self.assertEqual(self.gov.affordable_calls("a", 0.1), 10)

    def test_forecast(self):
        self.assertEqual(self.gov.forecast("a", 5, 0.1), 500)


class AttributionTests(unittest.TestCase):
    def setUp(self):
        self.gov = sg.SpendGovernor()
        self.gov.set_budget("a", 10.0)
        self.gov.set_budget("b", 10.0)
        self.gov.charge("a", 0.3, "gpt-4o", "llm")
        self.gov.charge("a", 0.2, "gpt-4o", "tool")
        self.gov.charge("b", 0.5, "deepseek", "llm")

    def test_by_agent(self):
        self.assertEqual(self.gov.by_agent()["a"], 500)

    def test_by_model(self):
        self.assertEqual(self.gov.by_model()["gpt-4o"], 500)

    def test_by_kind(self):
        self.assertEqual(self.gov.by_kind()["llm"], 800)

    def test_top_spenders(self):
        top = self.gov.top_spenders()
        self.assertEqual(len(top), 2)
        # a 与 b 花费相同（各 0.5 元），都应进入 top 且金额正确
        self.assertEqual(dict(top)["a"], 0.5)
        self.assertEqual(dict(top)["b"], 0.5)

    def test_events_filter(self):
        self.assertEqual(len(self.gov.events_for(agent="a")), 2)
        self.assertEqual(len(self.gov.events_for(kind="tool")), 1)

    def test_alerts(self):
        self.gov.set_budget("c", 1.0, warn_ratio=0.5)
        self.gov.charge("c", 0.6)
        self.assertTrue(any("c" in a for a in self.gov.alerts()))

    def test_report(self):
        r = self.gov.report()
        self.assertIn("成本归因报告", r)
        self.assertIn("总支出", r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
