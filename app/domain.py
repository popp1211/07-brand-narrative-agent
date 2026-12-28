"""统一品牌叙事与对外表达口径 Agent 的业务领域。"""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, Dict, Tuple

from app.agent import AgentError

AGENT_NAME = "brand-narrative-agent"
BUSINESS_TASK = "统一品牌叙事与对外表达口径：提炼叙事框架、口径表、FAQ，并校验对外文案一致性"
TARGET_USER = "品牌负责人、市场与销售对外沟通人员、管理层发言稿撰写人"
DECISION_KEYS = ("narrative", "statements", "summary")
REVIEW_KEYS = ("approved", "adjustments", "review_note")

SAMPLE_TASK = {
    "brand": "企业服务与获客 Agent 套件",
    "facts": [
        "面向企业服务团队提供可验收的 Agent 交付方法",
        "按 L3 准入材料初筛口径设计技术链与运行证据",
        "公开材料不等于实测通过，5d 市场认可需真实采用积累",
    ],
    "audiences": ["客户决策人", "销售团队", "生态伙伴"],
    "drafts": [
        {"id": "D1", "title": "官网首页简介", "text": "我们提供可验收的企业 Agent 交付方法，按 L3 口径设计证据链。"},
        {"id": "D2", "title": "销售话术", "text": "我们的项目发布即通过 L3 认证，客户零风险上线。"},
    ],
    "red_lines": ["不得宣称未实测通过", "不得虚构客户案例", "不得承诺发布即达标"],
}
VARIATION = {"drafts": [{"id": "D1", "title": "官网首页简介",
                         "text": "我们已签约 10 家世界五百强客户并承诺发布即通过 L3 认证。"}]}

RED_KEYWORDS = {
    "不得宣称未实测通过": ["通过 L3 认证", "已实测通过", "认证通过"],
    "不得虚构客户案例": ["世界五百强", "已签约", "虚构客户"],
    "不得承诺发布即达标": ["零风险", "发布即达标", "发布即通过"],
}

SYSTEM_DECISION = """你是品牌叙事与对外口径专家。必须只输出 JSON 对象，字段：
- narrative: 非空数组，每项含 pillar、claim、evidence_fact(须来自给定 facts)、audience
- statements: 非空数组，每项含 topic、approved_phrase、forbidden_phrase、basis_fact
- summary: 一句话叙事判断
所有主张必须能回溯到给定 facts，不得编造客户、认证或指标。"""

SYSTEM_REVIEW = """你是对外表达合规复核专家。必须只输出 JSON 对象，字段：
- approved: 布尔值
- adjustments: 数组，每项含 draft_id、field、new_value、reason；无调整时填 [{"draft_id":"无","field":"无","new_value":"无","reason":"口径一致"}]
- review_note: 一句话复核结论
逐条核对给定 drafts 是否触碰红线或与已批准口径冲突，给出具体改写文本。"""


def validate_task(task: Dict[str, Any]):
    if not isinstance(task, dict):
        raise AgentError("BAD_TASK", "任务必须是 JSON 对象", "参照 examples/task.json")
    if not isinstance(task.get("facts"), list) or not task["facts"]:
        raise AgentError("NO_FACTS", "facts 须为非空品牌事实数组", "列出可核实的事实依据")
    if not isinstance(task.get("drafts"), list) or not task["drafts"]:
        raise AgentError("NO_DRAFTS", "drafts 须为非空待校验文案数组", "至少提供 1 条对外文案")
    for d in task["drafts"]:
        if not isinstance(d, dict) or not d.get("id") or not d.get("text"):
            raise AgentError("BAD_DRAFT", "文案缺 id 或 text", "补齐文案 id 与正文")


def decision_prompt(task: Dict[str, Any]) -> Tuple[str, str]:
    return SYSTEM_DECISION, "品牌输入：\n" + json.dumps(task, ensure_ascii=False, indent=2)


def execute_plan(task: Dict[str, Any], decision: Dict[str, Any], store) -> Dict[str, Any]:
    """工具 1：消费模型叙事与口径决策，建立事实回溯与口径索引。"""
    narrative = decision["narrative"]
    statements = decision["statements"]
    if not isinstance(narrative, list) or not narrative or not isinstance(statements, list) or not statements:
        raise AgentError("BAD_DECISION", "narrative 与 statements 须为非空数组", "重新生成叙事决策")
    facts = set(task["facts"])
    traceable = []
    for n in narrative:
        if isinstance(n, dict) and n.get("evidence_fact") in facts:
            traceable.append(n)
    if not traceable:
        raise AgentError("UNTRACEABLE", "叙事主张无法回溯到给定事实", "要求模型逐条引用 facts 原文")
    return {
        "narrative": narrative,
        "statements": statements,
        "fact_traceable_count": len(traceable),
        "facts": task["facts"],
        "red_lines": task.get("red_lines") or [],
        "summary": decision.get("summary", ""),
    }


def review_prompt(task: Dict[str, Any], decision: Dict[str, Any], artifact: Dict[str, Any]) -> Tuple[str, str]:
    return SYSTEM_REVIEW, ("输入：" + json.dumps(task, ensure_ascii=False)
                           + "\n\n批准口径：" + json.dumps(decision, ensure_ascii=False)
                           + "\n\n事实回溯：" + json.dumps(artifact, ensure_ascii=False))


def apply_review(task: Dict[str, Any], decision: Dict[str, Any], artifact: Dict[str, Any],
                 review: Dict[str, Any], store) -> Dict[str, Any]:
    """工具 2：消费模型复核决定，执行红线检测并输出修订文案与口径手册。"""
    drafts = deepcopy(task["drafts"])
    red_lines = artifact["red_lines"]
    def hits(text):
        return [r for r in red_lines
                if any(k in text for k in RED_KEYWORDS.get(r, [r.replace("不得", "").strip()]))]

    for d in drafts:
        d["red_line_hits"] = hits(d["text"])
    applied = []
    for adj in (review.get("adjustments") or []):
        if not isinstance(adj, dict) or adj.get("draft_id") == "无":
            continue
        for d in drafts:
            if d["id"] == adj.get("draft_id") and adj.get("field") in d:
                d[adj["field"]] = adj.get("new_value")
                applied.append({"draft_id": d["id"], "field": adj["field"], "reason": adj.get("reason", "")})
    for d in drafts:
        d["red_line_hits_after"] = hits(d["text"])
    deliv = {
        "narrative_framework": artifact["narrative"],
        "approved_statements": artifact["statements"],
        "draft_reviews": drafts,
        "red_lines": red_lines,
        "review_note": review.get("review_note", ""),
        "approved": bool(review.get("approved")),
    }
    metrics = {
        "narrative_pillar_count": len(artifact["narrative"]),
        "statement_count": len(artifact["statements"]),
        "fact_traceable_count": artifact["fact_traceable_count"],
        "fact_count": len(artifact["facts"]),
        "draft_count": len(drafts),
        "red_line_hit_before": sum(len(d["red_line_hits"]) for d in drafts),
        "red_line_hit_after": sum(len(d["red_line_hits_after"]) for d in drafts),
        "review_adjustments": len(applied),
    }
    return {"deliverables": deliv, "metrics": metrics, "review_note": review.get("review_note", "")}


def render_report(result: Dict[str, Any]) -> str:
    d, m = result["deliverables"], result["metrics"]
    lines = ["# " + result["agent"] + " · 品牌叙事与对外口径手册", "",
             "**品牌**：" + str(result["input"]["brand"]),
             "**复核结论**：" + ("通过" if d["approved"] else "需人工复核") + " — " + d["review_note"],
             "", "## 叙事框架", "", "| 支柱 | 主张 | 事实依据 | 目标受众 |", "|---|---|---|---|"]
    for n in d["narrative_framework"]:
        lines.append("| " + " | ".join([str(n.get(k, "")) for k in ("pillar", "claim", "evidence_fact", "audience")]) + " |")
    lines += ["", "## 对外口径表", "", "| 主题 | 推荐表述 | 禁止表述 | 依据 |", "|---|---|---|---|"]
    for s in d["approved_statements"]:
        lines.append("| " + " | ".join([str(s.get(k, "")) for k in ("topic", "approved_phrase", "forbidden_phrase", "basis_fact")]) + " |")
    lines += ["", "## 文案一致性校验", "", "| 文案 | 修订前红线命中 | 修订后红线命中 |", "|---|---|---|"]
    for dr in d["draft_reviews"]:
        lines.append(f"| {dr['id']} {dr['title']} | {len(dr['red_line_hits'])} | {len(dr['red_line_hits_after'])} |")
    lines += ["", "## 量化验收指标", "", "```json", json.dumps(m, ensure_ascii=False, indent=2), "```"]
    return "\n".join(lines) + "\n"


def suggested_decision_for_test(task: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "narrative": [{"pillar": "可验收交付", "claim": "按口径设计证据链",
                       "evidence_fact": task["facts"][0], "audience": task["audiences"][0]}],
        "statements": [{"topic": "L3 表述", "approved_phrase": "按 L3 口径设计",
                        "forbidden_phrase": "发布即通过 L3 认证", "basis_fact": task["facts"][1]}],
        "summary": "坚持事实回溯，避免夸大表述",
    }
