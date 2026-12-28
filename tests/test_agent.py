"""离线单元测试：仅覆盖输入校验、状态机与工具函数，不替代正式模型的 L3 实测。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import domain  # noqa: E402
from app.agent import AgentError, StateStore, parse_json_object  # noqa: E402


class TestOffline(unittest.TestCase):
    def test_sample_task_valid(self):
        domain.validate_task(domain.SAMPLE_TASK)

    def test_missing_required_field_rejected(self):
        with self.assertRaises(AgentError):
            domain.validate_task({})

    def test_parse_json_object(self):
        self.assertEqual(parse_json_object('```json\n{"a": 1}\n```'), {"a": 1})

    def test_state_store(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            s = StateStore(Path(d), "unit-1")
            s.commit("step1", "ok", {"summary": "done"})
            s2 = StateStore(Path(d), "unit-1")
            self.assertEqual(s2.state["status"], "ok")
            self.assertEqual(len(s2.state["steps"]), 1)

    def test_domain_tools_pure(self):
        task = domain.SAMPLE_TASK
        decision = domain.suggested_decision_for_test(task)
        out = domain.execute_plan(task, decision, None)
        self.assertIsInstance(out, dict)
        self.assertTrue(out)


if __name__ == "__main__":
    unittest.main()
