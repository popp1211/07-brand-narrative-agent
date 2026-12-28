"""正式命令行入口：python -m app run / serve / validate。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app import domain
from app.agent import AgentError, OpenAICompatClient, run_task


def cmd_run(a):
    task = json.loads(Path(a.input).read_text(encoding="utf-8"))
    try:
        if a.check_config:
            domain.validate_task(task)
            print("[OK] 输入业务任务校验通过（未调用模型）")
            return 0
        result = run_task(domain, task, a.out, task_id=a.task_id)
    except AgentError as exc:
        print(f"[FAILED] {exc.code}: {exc.message}", file=sys.stderr)
        if exc.fix:
            print("[FIX] " + exc.fix, file=sys.stderr)
        return 1
    print(f"[OK] task={result['task_id']} agent={result['agent']}")
    print("[ARTIFACTS] " + str(Path(a.out).resolve()))
    print("[METRICS] " + json.dumps(result["metrics"], ensure_ascii=False))
    return 0


def cmd_serve(a):
    from app.server import main as serve_main
    sys.argv = ["server.py", "--host", a.host, "--port", str(a.port), "--data-dir", a.data_dir]
    serve_main()
    return 0


def main():
    p = argparse.ArgumentParser(description=domain.AGENT_NAME + " — " + domain.BUSINESS_TASK)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="执行业务任务（正式路径，调用真实模型）")
    r.add_argument("--input", default="examples/task.json")
    r.add_argument("--out", default="output/run")
    r.add_argument("--task-id", default=None)
    r.add_argument("--check-config", action="store_true", help="仅校验输入，不调用模型")
    s = sub.add_parser("serve", help="启动 HTTP API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--data-dir", default="output/tasks")
    a = p.parse_args()
    if a.cmd == "run":
        return cmd_run(a)
    if a.cmd == "serve":
        return cmd_serve(a)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
