"""统一执行内核：真实模型决策 -> 消费决策的工具 -> 可验收产物。

正式路径只调用 OpenAI 兼容真实模型接口，不使用模拟模型或固定返回。
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class AgentError(Exception):
    """可定位的执行错误，禁止吞掉后返回伪成功。"""

    def __init__(self, code: str, message: str, fix: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.fix = fix


class OpenAICompatClient:
    """OpenAI 兼容 /chat/completions 客户端；真实模型参与任务判断。"""

    def __init__(self, base_url: str = "", api_key: str = "", model: str = "",
                 timeout: int = 60, max_retries: int = 2):
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
        self.model = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.timeout = timeout
        self.max_retries = max_retries
        self.calls = []
        if not self.api_key:
            raise AgentError("MISSING_API_KEY",
                             "未配置 OPENAI_API_KEY，正式路径必须有真实模型参与",
                             "在 .env 或环境变量中设置 OPENAI_API_KEY、OPENAI_BASE_URL、OPENAI_MODEL")

    def chat_json(self, system: str, user: str, temperature: float = 0.1) -> Dict[str, Any]:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last = None
        started = time.monotonic()
        for attempt in range(self.max_retries + 1):
            try:
                req = Request(
                    self.base_url + "/chat/completions",
                    data=body,
                    method="POST",
                    headers={
                        "Authorization": "Bearer " + self.api_key,
                        "Content-Type": "application/json",
                        "User-Agent": "enterprise-growth-agents/1.0",
                    },
                )
                with urlopen(req, timeout=self.timeout) as resp:
                    data = json.load(resp)
                content = data["choices"][0]["message"]["content"]
                parsed = parse_json_object(content)
                self.calls.append({
                    "at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                    "model": self.model,
                    "latency_ms": round((time.monotonic() - started) * 1000, 1),
                    "usage": data.get("usage") or {},
                    "prompt_chars": len(system) + len(user),
                })
                return parsed
            except HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:400]
                last = f"HTTP {exc.code}: {detail}"
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except (URLError, TimeoutError, OSError, ValueError, KeyError, IndexError) as exc:
                last = f"{type(exc).__name__}: {exc}"
                if attempt < self.max_retries:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                break
        raise AgentError("MODEL_CALL_FAILED", "真实模型调用失败：" + str(last),
                         "检查 OPENAI_BASE_URL/OPENAI_API_KEY/OPENAI_MODEL 及模型额度后重试")


def parse_json_object(text: str) -> Dict[str, Any]:
    """从模型输出中稳定解析 JSON 对象，拒绝空结果。"""
    if not isinstance(text, str) or not text.strip():
        raise AgentError("MODEL_EMPTY", "模型返回空内容", "检查模型是否支持 response_format=json_object")
    raw = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", raw, re.S)
    if fence:
        raw = fence.group(1).strip()
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            raise AgentError("MODEL_BAD_JSON", "模型输出不是合法 JSON 对象", "降低 temperature 或更换结构化输出能力更强的模型")
        obj = json.loads(raw[start:end + 1])
    if not isinstance(obj, dict) or not obj:
        raise AgentError("MODEL_BAD_JSON", "模型输出不是非空 JSON 对象", "检查提示词与模型 structured output 支持")
    return obj


class StateStore:
    """任务状态机：每步提交后自动写入，下一步读取上一步产物，支持查询与复现。"""

    def __init__(self, out_dir: Path, task_id: str):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.task_id = task_id
        self.path = self.out_dir / "state.json"
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            self.state = {
                "task_id": task_id,
                "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                "status": "created",
                "steps": [],
                "artifacts": {},
            }
            self._flush()

    def commit(self, step: str, status: str, payload: Dict[str, Any]):
        self.state["status"] = status
        self.state["updated_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat()
        self.state["steps"].append({
            "step": step,
            "status": status,
            "at": self.state["updated_at"],
            "summary": payload.get("summary", ""),
        })
        self.state["artifacts"] = {**self.state["artifacts"], **payload}
        self._flush()

    def fail(self, step: str, code: str, message: str, fix: str):
        self.state["status"] = "failed"
        self.state["updated_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat()
        self.state["steps"].append({"step": step, "status": "failed",
                                    "at": self.state["updated_at"], "error": message, "fix": fix})
        self.state["error"] = {"code": code, "message": message, "fix": fix}
        self._flush()

    def _flush(self):
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)


def require_keys(obj: Dict[str, Any], keys: Tuple[str, ...], step: str):
    # 空数组是合法业务结论（例如「无调整」「无阻塞」），只有缺失、None、空串或空对象才算缺字段
    missing = [k for k in keys if k not in obj or obj[k] is None or obj[k] == "" or obj[k] == {}]
    if missing:
        raise AgentError("DECISION_INCOMPLETE",
                         f"{step} 模型决策缺少必要字段：{', '.join(missing)}",
                         "检查模型结构化输出字段要求，或换用支持 json_object 的模型")


REQUIRED_STEPS = ("input_validation", "model_decision", "tool_execution",
                  "model_review", "delivery")


def verify_delivery(final: Dict[str, Any], out_dir: Path, steps: list,
                    state_path: Path | None = None) -> Dict[str, Any]:
    """交付门禁：核对必需产物、量化指标与状态步骤，缺任一项即拒绝标记完成。"""
    problems = []
    for name in ("result.json", "metrics.json", "report.md"):
        p = out_dir / name
        if not p.exists() or p.stat().st_size == 0:
            problems.append("缺少或为空的交付文件：" + name)
    if state_path is not None and (not state_path.exists() or state_path.stat().st_size == 0):
        problems.append("缺少状态原件：state.json")
    metrics = final.get("metrics") or {}
    if not isinstance(metrics, dict) or not metrics:
        problems.append("metrics 不是非空对象")
    else:
        nums = [v for v in metrics.values()
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not nums:
            problems.append("metrics 未包含可量化数值")
        elif not any(v > 0 for v in nums):
            problems.append("metrics 未包含正数量化指标")
    deliverables = final.get("deliverables") or {}
    if not isinstance(deliverables, dict) or not deliverables:
        problems.append("deliverables 不是非空对象")
    else:
        for k, v in deliverables.items():
            if v is None or v == "" or v == {} or v == []:
                problems.append("交付物字段为空：" + str(k))
    seen = [s.get("step") for s in steps if isinstance(s, dict) and s.get("status") != "failed"]
    for step in REQUIRED_STEPS:
        if step not in seen:
            problems.append("状态机缺少步骤：" + step)
    if problems:
        raise AgentError("DELIVERY_INCOMPLETE",
                         "交付验收未通过：" + "；".join(problems),
                         "检查 domain.apply_review / render_report 与 state.json 后重试")
    return {
        "checked_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "artifacts": ["result.json", "metrics.json", "report.md", "state.json"],
        "metrics_keys": sorted(metrics),
        "deliverables_keys": sorted(deliverables),
        "steps": list(REQUIRED_STEPS),
        "result": "passed",
    }


def run_task(domain: Any, task: Dict[str, Any], out_dir: str | Path,
             client: OpenAICompatClient | None = None, task_id: str | None = None) -> Dict[str, Any]:
    """完整业务闭环：模型决策 -> 工具执行 -> 模型复核 -> 工具落地与验收产物。"""
    out_dir = Path(out_dir)
    tid = task_id or uuid.uuid4().hex[:12]
    store = StateStore(out_dir, tid)
    try:
        domain.validate_task(task)
        store.commit("input_validation", "validated", {"summary": "输入业务任务校验通过"})

        llm = client or OpenAICompatClient()

        # 步骤 1：真实模型作出影响执行的业务判断
        sys1, usr1 = domain.decision_prompt(task)
        decision = llm.chat_json(sys1, usr1)
        require_keys(decision, domain.DECISION_KEYS, "plan")
        store.commit("model_decision", "decided", {"decision": decision,
                                                   "summary": "模型输出结构化业务决策"})

        # 步骤 2：工具消费模型决策，真实改变业务对象
        artifact = domain.execute_plan(task, decision, store)
        if not isinstance(artifact, dict) or not artifact:
            raise AgentError("TOOL_NO_ARTIFACT", "工具执行未产生业务对象", "检查 domain.execute_plan")
        store.commit("tool_execution", "executed", {"artifact": artifact,
                                                    "summary": "工具按模型决策生成业务对象"})

        # 步骤 3：真实模型复核业务对象，给出调整决定
        sys2, usr2 = domain.review_prompt(task, decision, artifact)
        review = llm.chat_json(sys2, usr2)
        require_keys(review, domain.REVIEW_KEYS, "review")
        store.commit("model_review", "reviewed", {"review": review,
                                                  "summary": "模型复核业务对象并给出修订决定"})

        # 步骤 4：工具按复核决定落地最终可验收产物与量化指标
        final = domain.apply_review(task, decision, artifact, review, store)
        require_keys(final, ("metrics", "deliverables"), "finalize")
        result = {
            "task_id": tid,
            "agent": domain.AGENT_NAME,
            "business_task": domain.BUSINESS_TASK,
            "target_user": domain.TARGET_USER,
            "status": "completed",
            "input": task,
            "decision": decision,
            "review": review,
            "artifact": artifact,
            "deliverables": final["deliverables"],
            "metrics": final["metrics"],
            "steps": store.state["steps"],
            "evidence": {
                "model": llm.model,
                "base_url": llm.base_url,
                "mode": "real_model",
                "review_note": final.get("review_note", ""),
                "model_calls": getattr(llm, "calls", []),
            },
        }
        (out_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / "metrics.json").write_text(json.dumps(final["metrics"], ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / "report.md").write_text(domain.render_report(result), encoding="utf-8")
        store.commit("delivery", "completed", {"summary": "可验收产物与量化指标已落盘"})
        check = verify_delivery(final, out_dir, store.state["steps"], store.path)
        result["steps"] = store.state["steps"]
        result["evidence"]["delivery_check"] = check
        (out_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except AgentError as exc:
        store.fail("execution", exc.code, exc.message, exc.fix)
        raise
    except Exception as exc:  # noqa: BLE001 - 明确记录失败原因，不伪成功
        store.fail("execution", "UNEXPECTED_ERROR", f"{type(exc).__name__}: {exc}",
                   "检查输入与依赖后重试，参考 state.json 中的失败步骤")
        raise AgentError("UNEXPECTED_ERROR", f"{type(exc).__name__}: {exc}",
                         "检查 state.json 定位失败步骤") from exc
