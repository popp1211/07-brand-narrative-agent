"""入口契约离线测试：验证 CLI/HTTP 入口、交付门禁与任务索引，不替代真实模型实测。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import domain  # noqa: E402
from app.agent import AgentError, verify_delivery  # noqa: E402
from app.server import TaskManager  # noqa: E402


class TestContract(unittest.TestCase):
    def test_cli_help(self):
        p = subprocess.run([sys.executable, "-m", "app", "--help"],
                           cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertIn("run", p.stdout)
        self.assertIn("serve", p.stdout)

    def test_cli_check_config(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "task.json"
            f.write_text(json.dumps(domain.SAMPLE_TASK, ensure_ascii=False), encoding="utf-8")
            p = subprocess.run([sys.executable, "-m", "app", "run", "--input", str(f), "--check-config"],
                               cwd=str(ROOT), capture_output=True, text=True)
            self.assertEqual(p.returncode, 0)
            self.assertIn("OK", p.stdout)

    def test_task_manager_index_and_sanitization(self):
        with tempfile.TemporaryDirectory() as d:
            m = TaskManager(Path(d))
            m._worker = lambda *args: None  # 离线契约测试不启动真实模型线程
            self.assertIsNone(m.folder("../escape"))
            tid, replay = m.submit(domain.SAMPLE_TASK, "demo-key-1")
            self.assertFalse(replay)
            tid2, replay2 = m.submit(domain.SAMPLE_TASK, "demo-key-1")
            self.assertEqual(tid, tid2)
            self.assertTrue(replay2)
            self.assertEqual(len(m.list_tasks()), 1)

    def test_delivery_gate_rejects_missing_artifacts(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(AgentError) as ctx:
                verify_delivery({"metrics": {"count": 1}, "deliverables": {"x": "y"}},
                                Path(d), [])
            self.assertEqual(ctx.exception.code, "DELIVERY_INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
