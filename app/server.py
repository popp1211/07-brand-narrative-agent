"""正式 HTTP API 入口：提交任务、查询状态、取回可验收结果。"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.agent import AgentError, OpenAICompatClient, run_task
from app import domain


class TaskManager:
    """任务持久化与幂等管理：进程重启、客户端丢失任务号均可经正式接口找回。"""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.index_path = self.data_dir / "index.json"
        if self.index_path.exists():
            try:
                self.index = json.loads(self.index_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                self.index = {}
        else:
            self.index = {}
            self._persist()

    def _persist(self):
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.index, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.index_path)

    def _set_status(self, tid: str, status: str):
        with self.lock:
            if tid in self.index:
                self.index[tid]["status"] = status
                self._persist()

    def submit(self, task: dict, idempotency_key: str = "") -> tuple[str, bool]:
        with self.lock:
            if idempotency_key:
                for tid, meta in self.index.items():
                    if meta.get("idempotency_key") == idempotency_key:
                        return tid, True
            tid = uuid.uuid4().hex[:12]
            folder = self.data_dir / tid
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "input.json").write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
            self.index[tid] = {
                "task_id": tid,
                "status": "running",
                "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                "idempotency_key": idempotency_key,
            }
            self._persist()
            t = threading.Thread(target=self._worker, args=(tid, task, folder), daemon=True)
            t.start()
            return tid, False

    def _worker(self, tid, task, folder):
        try:
            run_task(domain, task, folder, task_id=tid)
            self._set_status(tid, "completed")
        except AgentError as exc:
            (folder / "error.json").write_text(
                json.dumps({"code": exc.code, "message": exc.message, "fix": exc.fix}, ensure_ascii=False, indent=2),
                encoding="utf-8")
            self._set_status(tid, "failed")

    def folder(self, tid: str) -> Path | None:
        if not tid or not all(c in "0123456789abcdef" for c in tid):
            return None
        p = self.data_dir / tid
        return p if p.is_dir() else None

    def list_tasks(self) -> list[dict]:
        with self.lock:
            items = []
            for tid in sorted(self.index, key=lambda k: self.index[k].get("created_at", ""), reverse=True):
                meta = dict(self.index[tid])
                folder = self.folder(tid)
                if folder is None:
                    continue
                sp = folder / "state.json"
                if sp.exists():
                    try:
                        st = json.loads(sp.read_text(encoding="utf-8"))
                        meta["state_status"] = st.get("status")
                        meta["steps"] = len(st.get("steps") or [])
                    except (ValueError, OSError):
                        pass
                meta["has_result"] = (folder / "result.json").exists()
                meta["has_report"] = (folder / "report.md").exists()
                items.append(meta)
            return items


def make_handler(manager: TaskManager):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            if parts == ["health"]:
                return self._send(200, {
                    "status": "ok", "agent": domain.AGENT_NAME, "version": "1.1.0",
                    "model_configured": bool(os.getenv("OPENAI_API_KEY")),
                    "endpoints": ["GET /health", "GET /tasks", "POST /tasks",
                                  "GET /tasks/<id>", "GET /tasks/<id>/result",
                                  "GET /tasks/<id>/report"],
                })
            if parts == ["tasks"]:
                items = manager.list_tasks()
                return self._send(200, {"tasks": items, "count": len(items)})
            if len(parts) >= 2 and parts[0] == "tasks":
                folder = manager.folder(parts[1])
                if not folder:
                    return self._send(404, {"code": "NOT_FOUND", "message": "任务不存在"})
                if len(parts) == 3 and parts[2] == "result":
                    rp = folder / "result.json"
                    if not rp.exists():
                        ep = folder / "error.json"
                        if ep.exists():
                            return self._send(422, json.loads(ep.read_text(encoding="utf-8")))
                        return self._send(202, {"status": "running"})
                    return self._send(200, json.loads(rp.read_text(encoding="utf-8")))
                if len(parts) == 3 and parts[2] == "report":
                    rp = folder / "report.md"
                    if not rp.exists():
                        return self._send(202, {"status": "running"})
                    return self._send(200, {"task_id": parts[1], "report": rp.read_text(encoding="utf-8")})
                if len(parts) == 2:
                    sp = folder / "state.json"
                    if sp.exists():
                        return self._send(200, json.loads(sp.read_text(encoding="utf-8")))
            return self._send(404, {"code": "NOT_FOUND", "message": "未知路径"})

        def do_POST(self):
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            if parts == ["tasks"]:
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    task = json.loads(self.rfile.read(n).decode("utf-8"))
                    if not isinstance(task, dict):
                        raise ValueError("任务必须是 JSON 对象")
                    domain.validate_task(task)
                    key = self.headers.get("Idempotency-Key", "") or ""
                    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", key):
                        key = ""
                    tid, replay = manager.submit(task, key)
                    return self._send(202, {"task_id": tid, "status": "accepted",
                                            "idempotent_replay": replay})
                except Exception as exc:  # noqa: BLE001
                    return self._send(400, {"code": "BAD_REQUEST", "message": str(exc)})
            return self._send(404, {"code": "NOT_FOUND", "message": "未知路径"})

        def log_message(self, fmt, *args):
            print("[HTTP]", self.address_string(), fmt % args, flush=True)

    return Handler


def main():
    import argparse
    p = argparse.ArgumentParser(description=domain.AGENT_NAME + " HTTP API")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--data-dir", default="output/tasks")
    a = p.parse_args()
    try:
        OpenAICompatClient()  # 启动时校验真实模型配置
    except AgentError as exc:
        raise SystemExit(exc.message + "；" + exc.fix)
    manager = TaskManager(Path(a.data_dir))
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(manager))
    print(f"{domain.AGENT_NAME} API listening on http://{a.host}:{a.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
