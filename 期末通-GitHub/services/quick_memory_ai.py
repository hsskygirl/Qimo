# -*- coding: utf-8 -*-
"""
考前速记 · AI 生成编排 + 内置示例内容。

- 示例内容（build_sample_pack）：未配置 API 时的可运行演示，明确标注「示例内容」，
  不冒充真实课程资料；
- AI 生成（generate_ai_and_save）：仅在用户显式点击按钮后调用，使用当前课程
  真实知识点/题目作为上下文，模型输出经解析 + 校验后落库；绝不刷新自动调用，
  绝不让学生每次浏览页面都产生 API 费用。
"""
import json
import re

from services import ai_service, api_settings_service, analysis_service, question_service
from services import quick_memory_service as qms

PROMPT_VERSION = "quick-memory-v1"
_MAX_OUTPUT_TOKENS = 3000
_TEMPERATURE = 0.2
_TIMEOUT = (10, 120)

_SYSTEM_PROMPT = """你是大学课程的「考前 30 分钟冲刺速记」生成助手。目标不是给完整课程总结，而是帮学生在考试前最后 30 分钟尽可能少丢分。

铁律：
1. 只保留最基础必记的定义、高频核心公式、易直接考查的关键结论、不记就丢分的必要条件、最易混淆的概念、可快速套用的解题步骤、易犯错的细节。
2. 内容必须极度精简：知识点一句话解释核心；公式直接给出并只解释必须的符号；使用条件必须明确；易错点一句话提醒。不写教材式大段说明，不放复杂证明/长篇推导/低价值拓展。
3. 严格控制 30 分钟记忆量：概念 ≤ 8 条、公式 ≤ 10 条、易错点 ≤ 10 条、记忆卡片 ≤ 15 张、自测题 ≤ 8 道。宁可少而精，不要多而杂。
4. 只输出 JSON（不要 Markdown 代码块、不要解释），结构如下：
{
 "title": "一句话标题",
 "note": "一句话说明本速记的内容来源与局限",
 "concepts": [{"chapter":"第三章","name":"条件概率","summary":"一句话解释","definition":"核心定义","explanation":"简明解释","key_points":["关键性质或结论"],"importance":"must|key|understand","basis":"重要程度依据"}],
 "formulas": [{"chapter":"第三章","name":"条件概率公式","latex":"P(A|B)=\\frac{P(AB)}{P(B)}","symbols":"P(A|B) 含义……","condition":"P(B)>0","scenario":"已知结果反推/条件限定下的概率","pitfall":"易错提醒"}],
 "pitfalls": [{"chapter":"第三章","name":"易错点标题","category":"概念混淆|遗漏条件|计算错误|思路错误|考试陷阱","mistake":"错误表现","correction":"正确记忆方法"}],
 "cards": [{"chapter":"第三章","front":"什么是条件概率？","back":"在事件 B 已发生的条件下，事件 A 发生的概率"}],
 "quiz": [{"qtype":"填空|判断|简答","question":"问题","answer":"答案","explanation":"简短解释"}]
}
5. importance 只能是 must（必须掌握）/ key（重点掌握）/ understand（了解即可）。
6. quiz 必须来自本次速记内容，以填空、判断、简短问答为主，不要复杂计算题。
7. 只依据提供的课程真实资料与常见考试规律给出内容；资料不足时如实说明，不要假装知道教师真实考试重点。"""


def _extract_json(content):
    if not isinstance(content, str) or not content.strip():
        raise ValueError("AI 未返回内容。")
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for idx, ch in enumerate(text):
            if ch in "[{":
                try:
                    obj, _ = decoder.raw_decode(text[idx:])
                    return obj
                except json.JSONDecodeError:
                    continue
        raise ValueError("AI 返回内容不是有效 JSON。")


def _str(value) -> str:
    return "" if value is None else str(value)


def _clean(value) -> str:
    return re.sub(r"\s+", " ", _str(value)).strip()


def _input_limit(settings: dict) -> int:
    try:
        return int((settings or {}).get("max_input_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def build_sample_pack() -> dict:
    """内置示例速记（概率论第三章），仅用于演示，明确标注非真实课程资料。"""
    chapter = "第三章 条件概率与独立性"
    concepts = [
        {
            "kind": qms.KIND_CONCEPT, "phase": "concept", "chapter": chapter,
            "name": "条件概率",
            "summary": "在事件 B 已发生的条件下，事件 A 发生的概率。",
            "content": {
                "definition": "设 $P(B)>0$，称 $P(A|B)=\\frac{P(AB)}{P(B)}$ 为在事件 B 发生的条件下事件 A 发生的条件概率。",
                "explanation": "把样本空间缩小到 B，在 B 内部看 A 所占的比例。",
                "key_points": ["必须满足 $P(B)>0$", "$P(\\cdot|B)$ 仍是概率，满足非负、规范性"],
            },
            "importance": qms.IMPORTANCE_MUST,
            "importance_basis": "示例内容：基础必考定义",
        },
        {
            "kind": qms.KIND_CONCEPT, "phase": "concept", "chapter": chapter,
            "name": "乘法公式",
            "summary": "由条件概率定义直接推出的联合概率计算式。",
            "content": {
                "definition": "$P(AB)=P(B)P(A|B)=P(A)P(B|A)$。",
                "explanation": "条件概率定义的等价变形，用于求两事件同时发生的概率。",
                "key_points": ["可推广到多个事件：$P(ABC)=P(A)P(B|A)P(C|AB)$"],
            },
            "importance": qms.IMPORTANCE_MUST,
            "importance_basis": "示例内容：基础必考结论",
        },
        {
            "kind": qms.KIND_CONCEPT, "phase": "concept", "chapter": chapter,
            "name": "全概率公式",
            "summary": "用完备事件组对复杂事件分段求和。",
            "content": {
                "definition": "若 $B_1,\\dots,B_n$ 为完备事件组，则 $P(A)=\\sum_{i=1}^{n}P(B_i)P(A|B_i)$。",
                "explanation": "把 A 拆成互斥的若干段 $AB_i$ 再分别求概率。",
                "key_points": ["事件组必须两两互斥且并集为 $\\Omega$（完备）", "常按『原因/分类』划分事件组"],
            },
            "importance": qms.IMPORTANCE_MUST,
            "importance_basis": "示例内容：高频计算套路",
        },
        {
            "kind": qms.KIND_CONCEPT, "phase": "concept", "chapter": chapter,
            "name": "贝叶斯公式",
            "summary": "已知结果 A，反求某个原因的条件概率。",
            "content": {
                "definition": "$P(B_i|A)=\\frac{P(B_i)P(A|B_i)}{\\sum_{j=1}^{n}P(B_j)P(A|B_j)}$。",
                "explanation": "『由果溯因』：先验 $P(B_i)$ 结合似然 $P(A|B_i)$ 求后验。",
                "key_points": ["分母是全概率 $P(A)$", "分子分母千万别写错位置"],
            },
            "importance": qms.IMPORTANCE_MUST,
            "importance_basis": "示例内容：高频计算套路",
        },
        {
            "kind": qms.KIND_CONCEPT, "phase": "concept", "chapter": chapter,
            "name": "事件的独立性",
            "summary": "一事件发生不影响另一事件发生的概率。",
            "content": {
                "definition": "若 $P(AB)=P(A)P(B)$，称 A 与 B 相互独立。",
                "explanation": "独立是乘法性质：$P(A|B)=P(A)$。",
                "key_points": ["独立 ≠ 互斥", "n 个事件独立需两两及任意组合都满足乘积式"],
            },
            "importance": qms.IMPORTANCE_KEY,
            "importance_basis": "示例内容：易考辨析点",
        },
        {
            "kind": qms.KIND_CONCEPT, "phase": "concept", "chapter": chapter,
            "name": "古典概型",
            "summary": "等可能基本事件下的计数概率。",
            "content": {
                "definition": "$P(A)=\\frac{m}{n}=\\frac{\\text{A 包含的基本事件数}}{\\text{基本事件总数}}$。",
                "explanation": "前提是基本事件等可能；关键是数清 m 和 n。",
                "key_points": ["有序/无序计数要统一", "注意重复与遗漏"],
            },
            "importance": qms.IMPORTANCE_KEY,
            "importance_basis": "示例内容：常见基础题型",
        },
    ]

    formulas = [
        {
            "kind": qms.KIND_FORMULA, "phase": "formula", "chapter": chapter,
            "name": "条件概率公式",
            "summary": "缩小样本空间后的比例。",
            "content": {
                "latex": "P(A|B)=\\frac{P(AB)}{P(B)}",
                "symbols": "$P(A|B)$：B 发生的条件下 A 的概率；$P(AB)$：A、B 同时发生。",
                "condition": "$P(B)>0$",
                "scenario": "在给定条件下求某事件的概率。",
                "pitfall": "分母是条件事件 B 的概率，不是 A 的。",
            },
        },
        {
            "kind": qms.KIND_FORMULA, "phase": "formula", "chapter": chapter,
            "name": "乘法公式",
            "summary": "求两事件同时发生的概率。",
            "content": {
                "latex": "P(AB)=P(B)P(A|B)",
                "symbols": "$P(A|B)$：B 发生条件下 A 的概率。",
                "condition": "两侧对应的条件概率有意义（分母 > 0）。",
                "scenario": "已知条件概率求联合概率。",
                "pitfall": "选对作为条件的那个事件，别把 P(A|B) 写成 P(B|A)。",
            },
        },
        {
            "kind": qms.KIND_FORMULA, "phase": "formula", "chapter": chapter,
            "name": "全概率公式",
            "summary": "按完备事件组分段求和。",
            "content": {
                "latex": "P(A)=\\sum_{i=1}^{n}P(B_i)P(A|B_i)",
                "symbols": "$B_i$：完备事件组（两两互斥、并为 $\\Omega$）。",
                "condition": "$B_1,\\dots,B_n$ 构成完备事件组。",
                "scenario": "直接求 P(A) 困难、但按『原因/分类』分段容易时。",
                "pitfall": "忘记验证事件组是否完备就套公式。",
            },
        },
        {
            "kind": qms.KIND_FORMULA, "phase": "formula", "chapter": chapter,
            "name": "贝叶斯公式",
            "summary": "由果溯因。",
            "content": {
                "latex": "P(B_i|A)=\\frac{P(B_i)P(A|B_i)}{\\sum_{j=1}^{n}P(B_j)P(A|B_j)}",
                "symbols": "分子为 $P(B_i)P(A|B_i)$，分母为全概率 $P(A)$。",
                "condition": "$B_1,\\dots,B_n$ 完备且 $P(A)>0$。",
                "scenario": "已知结果 A 发生，求是某个原因 B_i 引起的概率。",
                "pitfall": "分母漏加某一项 $P(B_j)P(A|B_j)$。",
            },
        },
        {
            "kind": qms.KIND_FORMULA, "phase": "formula", "chapter": chapter,
            "name": "独立性判定",
            "summary": "独立 ⇔ 乘积式成立。",
            "content": {
                "latex": "P(AB)=P(A)P(B)",
                "symbols": "A、B 相互独立。",
                "condition": "对 A、B 及其补事件的组合都成立。",
                "scenario": "判断两事件是否独立。",
                "pitfall": "用 $P(AB)=0$ 误判（那是互斥，不是独立）。",
            },
        },
        {
            "kind": qms.KIND_FORMULA, "phase": "formula", "chapter": chapter,
            "name": "古典概型概率",
            "summary": "有利基本事件数 ÷ 基本事件总数。",
            "content": {
                "latex": "P(A)=\\frac{m}{n}",
                "symbols": "$m$：A 包含的基本事件数；$n$：基本事件总数。",
                "condition": "基本事件等可能。",
                "scenario": "等可能概型下的计数求概率。",
                "pitfall": "计数时有序/无序不一致，导致分子分母口径不统一。",
            },
        },
    ]

    pitfalls = [
        {
            "kind": qms.KIND_PITFALL, "phase": "pitfall", "chapter": chapter,
            "name": "混淆 P(A|B) 与 P(AB)",
            "summary": "条件概率是缩小样本空间后的比例。",
            "content": {
                "category": "概念混淆",
                "mistake": "把『B 发生的条件下 A 发生』直接写成 $P(AB)$。",
                "correction": "$P(A|B)$ 的分母是 $P(B)$；$P(AB)$ 是二者同时发生，注意区别。",
            },
        },
        {
            "kind": qms.KIND_PITFALL, "phase": "pitfall", "chapter": chapter,
            "name": "套全概率/贝叶斯公式前未验证完备事件组",
            "summary": "完备事件组是公式前提。",
            "content": {
                "category": "遗漏条件",
                "mistake": "看到求和形式就套公式，没检查 $B_i$ 是否两两互斥且并为 $\\Omega$。",
                "correction": "先写出完备事件组，再套公式；条件不满足必错。",
            },
        },
        {
            "kind": qms.KIND_PITFALL, "phase": "pitfall", "chapter": chapter,
            "name": "贝叶斯分母漏加项",
            "summary": "分母是全概率。",
            "content": {
                "category": "计算错误",
                "mistake": "分母只写了分子那一项，漏掉其余 $P(B_j)P(A|B_j)$。",
                "correction": "先算分母全概率 $P(A)$，再求比值。",
            },
        },
        {
            "kind": qms.KIND_PITFALL, "phase": "pitfall", "chapter": chapter,
            "name": "把互斥当独立",
            "summary": "互斥与独立是两个概念。",
            "content": {
                "category": "思路错误",
                "mistake": "认为『互斥』等于『独立』。",
                "correction": "互斥是 $P(AB)=0$，独立是 $P(AB)=P(A)P(B)$；非零概率的互斥事件必不独立。",
            },
        },
        {
            "kind": qms.KIND_PITFALL, "phase": "pitfall", "chapter": chapter,
            "name": "古典概型计数重复或遗漏",
            "summary": "分子分母口径一致。",
            "content": {
                "category": "考试陷阱",
                "mistake": "基本事件是否等可能没确认，或有序/无序计数混用。",
                "correction": "明确基本事件等可能，分子分母用同一种计数方式（有序都有序、无序都无序）。",
            },
        },
    ]

    cards = [
        {"chapter": chapter, "front": "什么是条件概率？", "back": "在事件 B 已发生的条件下，事件 A 发生的概率：$P(A|B)=\\frac{P(AB)}{P(B)}$。"},
        {"chapter": chapter, "front": "全概率公式解决什么问题？", "back": "按完备事件组 $B_1,\\dots,B_n$ 分段求和：$P(A)=\\sum_i P(B_i)P(A|B_i)$。"},
        {"chapter": chapter, "front": "贝叶斯公式是什么？", "back": "已知结果 A 反求原因：$P(B_i|A)=\\frac{P(B_i)P(A|B_i)}{\\sum_j P(B_j)P(A|B_j)}$。"},
        {"chapter": chapter, "front": "独立与互斥的区别？", "back": "独立：$P(AB)=P(A)P(B)$；互斥：$P(AB)=0$。非零概率的互斥事件必不独立。"},
        {"chapter": chapter, "front": "古典概型概率公式？", "back": "$P(A)=\\frac{m}{n}$，前提是基本事件等可能。"},
    ]

    quiz = [
        {"qtype": "判断", "question": "若 $P(B)>0$，则 $P(A|B)=\\frac{P(AB)}{P(B)}$。", "answer": "正确", "explanation": "条件概率的定义。"},
        {"qtype": "填空", "question": "全概率公式要求事件组 $B_1,\\dots,B_n$ 满足______和______。", "answer": "两两互斥；并集为样本空间（完备事件组）", "explanation": "完备事件组是使用全概率/贝叶斯公式的前提。"},
        {"qtype": "简答", "question": "贝叶斯公式的分子是什么？", "answer": "$P(B_i)P(A|B_i)$", "explanation": "分母为全概率 $P(A)$。"},
        {"qtype": "判断", "question": "两个事件互斥，则它们一定相互独立。", "answer": "错误", "explanation": "互斥时 $P(AB)=0$，一般不等于 $P(A)P(B)$。"},
    ]

    return {
        "source": qms.SOURCE_SAMPLE,
        "title": "考前 30 分钟冲刺 · 概率论第三章（示例）",
        "content_note": "这是内置示例内容（概率论第三章：条件概率与独立性），仅用于演示考前速记功能，"
        "并非本课程真实资料，也不代表任何真实考试重点。",
        "items": concepts + formulas + pitfalls,
        "cards": cards,
        "quiz": quiz,
    }


# ---- AI 生成 ----
def _build_context(stats: dict) -> dict:
    kps = [
        {
            "name": kp["knowledge_point"],
            "question_count": kp["question_count"],
            "paper_count": kp["paper_count"],
            "years": kp["years"],
            "verified": kp["verified_association_count"] > 0,
        }
        for kp in (stats.get("knowledge_points") or [])[:30]
    ]
    return {
        "course_name": stats.get("course_name") or "",
        "data_case": stats.get("case"),
        "data_case_label": stats.get("case_label"),
        "limitations": stats.get("limitations") or [],
        "knowledge_points": kps,
        "question_type_distribution": (stats.get("question_type_distribution") or [])[:12],
    }


def build_messages(context: dict, settings: dict) -> list:
    body = json.dumps(context, ensure_ascii=False)
    limit = _input_limit(settings)
    # 上下文过长时做确定性裁剪：先裁 knowledge_points，再裁题型分布，最后整体截断。
    if limit > 0:
        while ai_service.estimate_input_tokens(
            [{"role": "system", "content": _SYSTEM_PROMPT}, {"role": "user", "content": body}]
        ) > limit and context.get("knowledge_points"):
            context["knowledge_points"] = context["knowledge_points"][:-5]
            body = json.dumps(context, ensure_ascii=False)
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": body},
    ]


def parse_payload(ai_text: str) -> dict:
    """解析并校验 AI 返回，归一化为可落库的 items/cards/quiz，坏结构安全跳过。"""
    data = _extract_json(ai_text)
    if not isinstance(data, dict):
        raise ValueError("AI 返回格式不正确：应为 JSON 对象。")

    warnings = []

    def _imp(v):
        return qms.normalize_importance(v)

    items = []
    for c in (data.get("concepts") or [])[: qms.MAX_CONCEPTS]:
        if not isinstance(c, dict) or not _clean(c.get("name")):
            continue
        items.append(
            {
                "kind": qms.KIND_CONCEPT, "phase": "concept",
                "chapter": _clean(c.get("chapter")),
                "name": _clean(c.get("name")),
                "summary": _clean(c.get("summary")),
                "content": {
                    "definition": _clean(c.get("definition")),
                    "explanation": _clean(c.get("explanation")),
                    "key_points": [str(x) for x in (c.get("key_points") or []) if str(x).strip()],
                    "evidence": _clean(c.get("evidence")),
                },
                "importance": _imp(c.get("importance")),
                "importance_basis": _clean(c.get("basis") or c.get("importance_basis")),
            }
        )

    for f in (data.get("formulas") or [])[: qms.MAX_FORMULAS]:
        if not isinstance(f, dict):
            continue
        if not _clean(f.get("name")) or not _clean(f.get("latex")):
            continue
        items.append(
            {
                "kind": qms.KIND_FORMULA, "phase": "formula",
                "chapter": _clean(f.get("chapter")),
                "name": _clean(f.get("name")),
                "summary": _clean(f.get("summary")),
                "content": {
                    "latex": _clean(f.get("latex")),
                    "symbols": _clean(f.get("symbols")),
                    "condition": _clean(f.get("condition")),
                    "scenario": _clean(f.get("scenario")),
                    "pitfall": _clean(f.get("pitfall")),
                },
                "importance": _imp(f.get("importance")),
                "importance_basis": _clean(f.get("basis") or f.get("importance_basis")),
            }
        )

    for p in (data.get("pitfalls") or [])[: qms.MAX_PITFALLS]:
        if not isinstance(p, dict):
            continue
        if not _clean(p.get("name")):
            continue
        items.append(
            {
                "kind": qms.KIND_PITFALL, "phase": "pitfall",
                "chapter": _clean(p.get("chapter")),
                "name": _clean(p.get("name")),
                "summary": _clean(p.get("summary") or p.get("correction")),
                "content": {
                    "category": _clean(p.get("category")),
                    "mistake": _clean(p.get("mistake")),
                    "correction": _clean(p.get("correction")),
                },
                "importance": qms.IMPORTANCE_KEY,
                "importance_basis": _clean(p.get("basis") or "AI 生成 · 系统建议"),
            }
        )

    cards = []
    for c in (data.get("cards") or [])[: qms.MAX_CARDS]:
        if not isinstance(c, dict):
            continue
        front, back = _clean(c.get("front")), _clean(c.get("back"))
        if not front or not back:
            continue
        cards.append({"chapter": _clean(c.get("chapter")), "front": front, "back": back})

    quiz = []
    for q in (data.get("quiz") or [])[: qms.MAX_QUIZ]:
        if not isinstance(q, dict):
            continue
        question, answer = _clean(q.get("question")), _clean(q.get("answer"))
        if not question:
            continue
        qtype = _clean(q.get("qtype")) or "简答"
        if qtype not in ("填空", "判断", "简答"):
            qtype = "简答"
        quiz.append(
            {
                "qtype": qtype, "question": question, "answer": answer,
                "explanation": _clean(q.get("explanation")),
            }
        )

    if not items and not cards and not quiz:
        raise ValueError("AI 返回内容未能通过校验（没有有效的概念/公式/易错点/卡片/自测）。")

    return {
        "source": qms.SOURCE_AI,
        "title": _clean(data.get("title")) or "考前 30 分钟冲刺（AI 生成）",
        "content_note": _clean(data.get("note")) or "本速记由 AI 生成，重要程度为系统建议，不代表真实考试重点。",
        "items": items,
        "cards": cards,
        "quiz": quiz,
        "warnings": warnings,
    }


def generate_ai_and_save(course_id) -> dict:
    """AI 生成速记并落库（仅用户显式触发）。返回 {ok, pack, warnings}；失败抛异常。"""
    settings = api_settings_service.get_settings()
    if not api_settings_service.is_configured(settings):
        raise ai_service.AIServiceError(
            "尚未配置 API，请先到「我的课程 → API 设置」配置后再使用 AI 生成。"
        )
    stats = analysis_service.compute_course_analysis(course_id)
    if stats.get("valid_question_count", 0) == 0:
        raise ValueError(
            "当前课程没有符合分析条件的有效题目，无法 AI 生成速记。"
            "请先到「PDF 解析」完成题目确认与复核，或改用「示例速记」。"
        )
    context = _build_context(stats)
    messages = build_messages(context, settings)
    content = ai_service.chat_completion(
        messages, max_tokens=_MAX_OUTPUT_TOKENS, temperature=_TEMPERATURE, timeout=_TIMEOUT
    )
    payload = parse_payload(content)
    payload["model"] = settings.get("model") or ""
    pack = qms.save_pack(course_id, payload)
    return {"ok": True, "pack": pack, "warnings": payload.get("warnings") or []}
