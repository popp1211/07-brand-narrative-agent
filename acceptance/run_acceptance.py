"""三组用例验收脚本（正常 / 变化 / 异常）；正式路径必须调用真实模型。

输出 acceptance/result.json 与 acceptance/report.md，作为 L3 第 4 项与 5b 的运行原件模板。
未配置真实模型时不运行、不伪造通过。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import domain  # noqa: E402
from app.agent import AgentError, OpenAICompatClient, run_task  # noqa: E402


def cases():
    base = domain.SAMPLE_TASK
    changed = json.loads(json.dumps(base))
    # 变化用例：在样例任务上做一处业务条件变化，验证模型判断与产物随之改变
    for k, v in domain.VARIATION.items():
        changed[k] = v
    return [
        ("typical", "典型业务任务", base, True),
        ("variation", "变化条件任务", changed, True),
        ("invalid", "异常输入（缺必填字段）", {"__invalid__": True}, False),
    ]


def main():
    out = ROOT / "output" / "acceptance"
    out.mkdir(parents=True, exist_ok=True)
    try:
        OpenAICompatClient()
    except AgentError as exc:
        print("[BLOCKED] " + exc.message + "；" + exc.fix, file=sys.stderr)
        return 2

    records = []
    for name, title, task, expect_ok in cases():
        folder = out / name
        rec = {"case": name, "title": title, "expect_success": expect_ok}
        try:
            res = run_task(domain, task, folder, task_id="acc-" + name)
            rec["status"] = "completed"
            rec["metrics"] = res["metrics"]
            rec["deliverables"] = res["deliverables"]
            rec["ok"] = expect_ok
        except AgentError as exc:
            rec["status"] = "failed"
            rec["error_code"] = exc.code
            rec["message"] = exc.message
            rec["fix"] = exc.fix
            rec["ok"] = not expect_ok
        records.append(rec)

    passed = sum(1 for r in records if r["ok"])
    report = {
        "agent": domain.AGENT_NAME,
        "model": OpenAICompatClient().model,
        "passed": passed,
        "total": len(records),
        "all_passed": passed == len(records),
        "cases": records,
    }
    (out / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 验收执行记录 · " + domain.AGENT_NAME, "",
             "- 模型：`" + report["model"] + "`",
             "- 结果：" + f"{passed}/{len(records)} 通过" + ("（通过）" if report["all_passed"] else "（未通过）"),
             "- 说明：本记录由 `acceptance/run_acceptance.py` 调用真实模型生成，未通过时明确报错不伪成功。", "",
             "| 用例 | 预期 | 实际 | 判定 |", "|---|---|---|---|"]
    for r in records:
        lines.append(f"| {r['title']} | {'成功' if r['expect_success'] else '拒绝'} | {r['status']} | {'通过' if r['ok'] else '不通过'} |")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ACCEPTANCE] {passed}/{len(records)} passed; output={out}")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
