"""正式验收脚本（正常 / 变化 / 异常输入 ×2）；必须调用真实模型。

包含变化复测断言、交付产物门禁与失败状态核验。
未配置真实模型时不运行、不伪造通过；退出码 2 表示执行障碍。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import domain  # noqa: E402
from app.agent import AgentError, OpenAICompatClient, REQUIRED_STEPS, run_task  # noqa: E402


def cases():
    base = domain.SAMPLE_TASK
    changed = json.loads(json.dumps(base))
    # 变化用例：在样例任务上改变业务条件，验证模型判断与产物随之改变
    for k, v in domain.VARIATION.items():
        changed[k] = v
    return [
        ("typical", "典型业务任务", base, True),
        ("variation", "变化条件任务", changed, True),
        ("invalid_missing", "异常输入（缺必填字段）", {"__invalid__": True}, False),
        ("invalid_type", "异常输入（非对象载荷）", ["not_a_task"], False),
    ]


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def check_artifacts(folder: Path, expect_ok: bool):
    """核对产物门禁与失败记录，返回问题列表（空表示通过）。"""
    problems = []
    sp = folder / "state.json"
    if not sp.exists():
        return ["缺少 state.json"]
    try:
        state = json.loads(sp.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        return ["state.json 解析失败：" + str(exc)]
    if expect_ok:
        for name in ("result.json", "metrics.json", "report.md"):
            p = folder / name
            if not p.exists() or p.stat().st_size == 0:
                problems.append("缺少或为空：" + name)
        steps = [s.get("step") for s in state.get("steps", []) if s.get("status") != "failed"]
        for step in REQUIRED_STEPS:
            if step not in steps:
                problems.append("状态机缺少步骤：" + step)
        rp = folder / "result.json"
        if rp.exists():
            result = json.loads(rp.read_text(encoding="utf-8"))
            if result.get("evidence", {}).get("delivery_check", {}).get("result") != "passed":
                problems.append("result.json 缺少已通过的 delivery_check")
            calls = result.get("evidence", {}).get("model_calls") or []
            if len(calls) < 2:
                problems.append("缺少两次真实模型调用记录（决策与复核）")
    else:
        if state.get("status") != "failed":
            problems.append("异常用例未标记 failed")
        err = state.get("error") or {}
        if not err.get("code") or not err.get("fix"):
            problems.append("异常用例未记录 error.code 与 fix")
    return problems


def main():
    out = ROOT / "output" / "acceptance"
    out.mkdir(parents=True, exist_ok=True)
    try:
        client = OpenAICompatClient()
    except AgentError as exc:
        print("[BLOCKED] " + exc.message + "；" + exc.fix, file=sys.stderr)
        return 2

    records = []
    for name, title, task, expect_ok in cases():
        folder = out / name
        rec = {"case": name, "title": title, "expect_success": expect_ok}
        try:
            res = run_task(domain, task, folder, task_id="acc-" + name, client=client)
            rec["status"] = "completed"
            rec["metrics"] = res["metrics"]
            rec["deliverables"] = res["deliverables"]
            rec["decision"] = res["decision"]
            rec["artifact"] = res["artifact"]
        except AgentError as exc:
            rec["status"] = "failed"
            rec["error_code"] = exc.code
            rec["message"] = exc.message
            rec["fix"] = exc.fix
        gate = check_artifacts(folder, expect_ok)
        rec["artifact_gate"] = "passed" if not gate else "failed"
        rec["artifact_gate_problems"] = gate
        rec["ok"] = (rec["status"] == ("completed" if expect_ok else "failed")) and not gate
        records.append(rec)

    by_name = {r["case"]: r for r in records}
    t, v = by_name["typical"], by_name["variation"]
    diff_fields = []
    if t.get("ok") and v.get("ok"):
        for field in ("decision", "artifact", "deliverables", "metrics"):
            if _dump(t.get(field)) != _dump(v.get(field)):
                diff_fields.append(field)
    variation_check = {
        "input_changed_fields": list(domain.VARIATION.keys()),
        "changed_output_fields": diff_fields,
        "chain": "输入变化 → 模型决策/工具动作变化 → 可验收产物与指标变化",
        "result": "passed" if diff_fields else "failed",
    }

    passed = sum(1 for r in records if r["ok"])
    all_passed = passed == len(records) and variation_check["result"] == "passed"
    report = {
        "agent": domain.AGENT_NAME,
        "model": client.model,
        "executed_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "passed": passed,
        "total": len(records),
        "variation_check": variation_check,
        "all_passed": all_passed,
        "cases": records,
    }
    (out / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 正式验收执行记录 · " + domain.AGENT_NAME, "",
             "- 模型：`" + client.model + "`",
             "- 结果：" + f"{passed}/{len(records)} 通过" + ("，变化复测通过" if variation_check["result"] == "passed" else "，变化复测未通过"),
             "- 说明：本记录由 `acceptance/run_acceptance.py` 调用真实模型生成，未配置真实模型时阻塞退出，不伪成功。", "",
             "| 用例 | 预期 | 实际 | 产物门禁 | 判定 |", "|---|---|---|---|---|"]
    for r in records:
        lines.append(f"| {r['title']} | {'成功' if r['expect_success'] else '拒绝'} | {r['status']} | {r['artifact_gate']} | {'通过' if r['ok'] else '不通过'} |")
    lines += ["", "## 变化复测对照", "",
              "- 变化输入字段：" + "、".join(variation_check["input_changed_fields"]),
              "- 随之变化的输出字段：" + ("、".join(diff_fields) if diff_fields else "无（未通过）"),
              "- 链路：" + variation_check["chain"],
              "- 组件级原件：`output/acceptance/typical/`、`output/acceptance/variation/`（各自含 `state.json`、`result.json`、`metrics.json`、`report.md`）", ""]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ACCEPTANCE] {passed}/{len(records)} passed; variation={variation_check['result']}; output={out}")
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
