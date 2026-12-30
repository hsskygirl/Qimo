# -*- coding: utf-8 -*-
"""AI 教学模块 · 结构化教学内容渲染（按任务类型分派）。

把统一外层结构中的 content 字段渲染为教学组件：知识点卡片、公式卡片、
解题步骤、错题分析、举一反三、考前复习等。所有正文经 utils.markdown_latex 安全渲染
（Markdown + LaTeX），模型返回的 HTML/脚本不会被执行。
"""
import streamlit as st

from utils import markdown_latex as ml


# ---------------------------------------------------------------------------
# 通用渲染助手
# ---------------------------------------------------------------------------
def _heading(text) -> None:
    if text and text.strip():
        st.markdown(f"**{text.strip()}**")


def _md(text) -> None:
    if text and str(text).strip():
        ml.render_markdown(str(text))


def _labeled(emoji, label, text) -> None:
    if text and str(text).strip():
        st.markdown(f"{emoji} **{label}**")
        _md(text)


def _list(emoji, label, items, numbered=False) -> None:
    items = [str(i).strip() for i in (items or []) if str(i).strip()]
    if not items:
        return
    st.markdown(f"{emoji} **{label}**")
    for idx, item in enumerate(items, start=1):
        if numbered:
            _md(f"{idx}. {item}")
        else:
            _md(f"- {item}")


def _formula_cards(items, *, name_key="name", latex_key="latex", note_key=None) -> None:
    for it in items or []:
        if not isinstance(it, dict):
            continue
        with st.container(border=True):
            if it.get(name_key):
                st.markdown(f"🧮 **{it[name_key]}**")
            if it.get(latex_key):
                _md("$$" + str(it[latex_key]) + "$$")
            if note_key and it.get(note_key):
                _md(it[note_key])


def _example_cards(items, *, problem_key="problem", solution_key="solution") -> None:
    for idx, it in enumerate(items or [], start=1):
        if not isinstance(it, dict):
            continue
        with st.container(border=True):
            st.markdown(f"**例题 {idx}**" if len(items or []) > 1 else "**例题**")
            if it.get(problem_key):
                _md(it[problem_key])
            if it.get(solution_key):
                st.markdown("**解**")
                _md(it[solution_key])


def _steps(items) -> None:
    for idx, it in enumerate(items or [], start=1):
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()
        st.markdown(f"**步骤 {idx}**" + (f" · {title}" if title else ""))
        if it.get("content"):
            _md(it["content"])


def _symbols(items) -> None:
    for it in items or []:
        if not isinstance(it, dict):
            continue
        symbol = str(it.get("symbol") or "").strip()
        meaning = str(it.get("meaning") or "").strip()
        if symbol and meaning:
            _md(f"- {symbol}　—　{meaning}")
        elif symbol:
            _md(f"- {symbol}")
        elif meaning:
            _md(f"- {meaning}")


def _practice_cards(items) -> None:
    for idx, it in enumerate(items or [], start=1):
        if not isinstance(it, dict):
            continue
        with st.container(border=True):
            st.markdown(f"**练习 {idx}**")
            if it.get("problem"):
                _md(it["problem"])
            if it.get("hint"):
                st.markdown("💡 **提示**")
                _md(it["hint"])


def _notes(metadata) -> None:
    notes = (metadata or {}).get("notes") or []
    for note in notes:
        if note:
            st.caption(f"ℹ️ {note}")


# ---------------------------------------------------------------------------
# 各任务渲染
# ---------------------------------------------------------------------------
def _render_knowledge(c) -> None:
    st.markdown(f"### 📌 {c.get('title') or c.get('topic') or '知识点讲解'}")
    _labeled("💡", "核心概念", c.get("core_concept"))
    _labeled("📘", "详细解释", c.get("explanation"))
    if c.get("key_formulas"):
        st.markdown("🧮 **关键公式**")
        _formula_cards(c["key_formulas"], note_key="meaning")
    if c.get("examples"):
        st.markdown("✏️ **例题**")
        _example_cards(c["examples"])
    _list("⚠️", "易错点", c.get("common_mistakes"))
    _labeled("✅", "小结", c.get("summary"))


def _render_problem(c) -> None:
    st.markdown("### 🧮 题目解析")
    if c.get("problem"):
        with st.container(border=True):
            st.markdown("**题目**")
            _md(c["problem"])
    _labeled("🧭", "解题思路", c.get("approach"))
    if c.get("steps"):
        st.markdown("📝 **分步推导**")
        _steps(c["steps"])
    if c.get("answer"):
        with st.container(border=True):
            st.markdown("🎯 **最终答案**")
            _md(c["answer"])
    _list("📚", "用到的知识点", c.get("knowledge_points"))
    _list("⚠️", "易错提醒", c.get("pitfalls"))


def _render_formula(c) -> None:
    st.markdown(f"### 🧾 {c.get('formula_name') or '公式讲解'}")
    if c.get("formula"):
        with st.container(border=True):
            _md("$$" + str(c["formula"]) + "$$")
    if c.get("symbols"):
        st.markdown("🔤 **符号解释**")
        _symbols(c["symbols"])
    _list("📌", "使用条件", c.get("conditions"))
    _labeled("🧩", "推导过程", c.get("derivation"))
    if c.get("example"):
        st.markdown("✏️ **应用例题**")
        with st.container(border=True):
            if c["example"].get("problem"):
                _md(c["example"]["problem"])
            if c["example"].get("solution"):
                st.markdown("**解**")
                _md(c["example"]["solution"])


def _render_wrong(c) -> None:
    st.markdown("### ❌ 错题辅导")
    if c.get("student_answer"):
        with st.container(border=True):
            st.markdown("✍️ **学生原始答案**")
            _md(c["student_answer"])
    if c.get("correct_answer"):
        with st.container(border=True):
            st.markdown("✅ **正确答案**")
            _md(c["correct_answer"])
    _list("🔍", "错误原因", c.get("error_causes"))
    if c.get("correct_solution"):
        st.markdown("📝 **正确解法**")
        _steps(c["correct_solution"])
    _list("🧠", "知识漏洞", c.get("knowledge_gaps"))
    if c.get("practice"):
        st.markdown("🎯 **针对性练习**")
        _practice_cards(c["practice"])


def _render_similar(c) -> None:
    st.markdown("### 🔁 举一反三")
    if c.get("original_problem"):
        with st.container(border=True):
            st.markdown("**原题**")
            _md(c["original_problem"])
    if c.get("difficulty_level"):
        st.caption(f"整体难度：{c['difficulty_level']}")

    def _variation_block(items, label):
        if not items:
            return
        st.markdown(f"{label}")
        for idx, it in enumerate(items, start=1):
            if not isinstance(it, dict):
                continue
            with st.container(border=True):
                head = f"**{label.strip()} {idx}**"
                if it.get("difficulty"):
                    head += f" · 难度：{it['difficulty']}"
                st.markdown(head)
                if it.get("problem"):
                    _md(it["problem"])
                if it.get("approach"):
                    st.markdown("🧭 **思路**")
                    _md(it["approach"])
                if it.get("answer"):
                    st.markdown("✅ **答案**")
                    _md(it["answer"])

    _variation_block(c.get("similar_problems"), "📌 相似题")
    _variation_block(c.get("variations"), "🔀 变式题")


def _render_exam(c) -> None:
    st.markdown("### 📅 考前复习")
    kps = c.get("knowledge_points") or []
    if kps:
        st.markdown("📚 **知识点清单**")
        for it in kps:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or "").strip()
            if not name:
                continue
            importance = str(it.get("importance") or "").strip()
            remark = str(it.get("remark") or "").strip()
            badge = {
                "必考重点": "🔴", "重要": "🟠", "了解": "🟢",
            }.get(importance, "⚪")
            line = f"- {badge} **{name}**"
            if importance:
                line += f"（{importance}）"
            _md(line)
            if remark:
                _md("  " + remark)
    if c.get("core_formulas"):
        st.markdown("🧮 **核心公式表**")
        _formula_cards(c["core_formulas"])
    _list("⚠️", "常见错误", c.get("common_mistakes"))
    if c.get("typical_questions"):
        st.markdown("🎯 **典型题型**")
        for it in c["typical_questions"]:
            if not isinstance(it, dict):
                continue
            ttype = str(it.get("type") or "").strip()
            desc = str(it.get("description") or "").strip()
            if ttype or desc:
                _md(f"- **{ttype}**：{desc}" if ttype else f"- {desc}")
    if c.get("practice"):
        st.markdown("✏️ **练习题**")
        _practice_cards(c["practice"])
    if c.get("plan"):
        st.markdown("🗓️ **考前复习计划**")
        for it in c["plan"]:
            if not isinstance(it, dict):
                continue
            phase = str(it.get("phase") or "").strip()
            task = str(it.get("task") or "").strip()
            duration = str(it.get("duration") or "").strip()
            parts = [p for p in (phase, task, duration) if p]
            if parts:
                _md("- " + " · ".join(parts))


def _render_follow_up(c) -> None:
    st.markdown("### 💬 回答")
    _md(c.get("answer"))
    _list("🔑", "关键要点", c.get("key_points"))
    _list("💬", "建议继续追问", c.get("follow_up_suggestions"))


_RENDERERS = {
    "knowledge_explanation": _render_knowledge,
    "problem_solving": _render_problem,
    "formula_explanation": _render_formula,
    "wrong_answer": _render_wrong,
    "similar_practice": _render_similar,
    "exam_review": _render_exam,
    "follow_up": _render_follow_up,
}


def render_content(task_type, content, metadata=None) -> None:
    """按任务类型渲染 content；未知任务时以纯文本安全展示。"""
    content = content if isinstance(content, dict) else {}
    renderer = _RENDERERS.get(task_type)
    if renderer is None:
        ml.render_plain_text(content)
        return
    renderer(content)
    _notes(metadata)
