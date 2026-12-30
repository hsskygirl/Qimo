# -*- coding: utf-8 -*-
"""AI 教学模块 · 用户输入组件（按任务动态展示字段，自动填充可确定的信息）。"""
import re

import streamlit as st

from services import (
    ai_teaching_context as ctx,
    ai_teaching_prompts as prompts,
    ai_teaching_service as service,
)
from ui.ai_teaching import state, task_selector

_EXAM_TYPES = ["期末考试", "期中考试", "结课考试", "补考/重修考试", "其他"]

# 输入控件键
_K = {
    "subject": "ait_subject",
    "topic": "ait_topic",
    "problem": "ait_problem",
    "student_answer": "ait_student_answer",
    "correct_answer": "ait_correct_answer",
    "exam_type": "ait_exam_type",
    "time": "ait_time",
    "weak": "ait_weak",
    "question": "ait_question",
    "quick_topic": "ait_quick_topic",
}

# 发送后需要清空「一次性」输入的标记（在下次渲染、控件实例化之前处理，避免
# StreamlitWidgetAlreadyInstantiatedError）
_CLEAR_FLAG = "ait_clear_inputs"


def _ensure_defaults() -> None:
    # 1) 处理「发送后清空输入」：必须在控件实例化之前改 session_state
    if st.session_state.pop(_CLEAR_FLAG, False):
        for key in ("problem", "student_answer", "correct_answer", "weak", "question"):
            st.session_state[key] = ""
    # 2) 初始化缺失的默认值
    if _K["subject"] not in st.session_state:
        st.session_state[_K["subject"]] = prompts.SUBJECT_TYPES[0]
    for key in (
        "topic", "problem", "student_answer", "correct_answer",
        "exam_type", "time", "weak", "question",
    ):
        if key not in st.session_state:
            st.session_state[key] = ""
    if _K["exam_type"] not in st.session_state or not st.session_state[_K["exam_type"]]:
        st.session_state[_K["exam_type"]] = _EXAM_TYPES[0]


def _known_topics(course_id) -> list:
    """当前课程已保存的知识点名称（供快速选择；最多 30 个，按课程维度缓存）。"""
    key = f"ait_known_topics_{course_id}"
    if key not in st.session_state:
        try:
            from services import analysis_service

            stats = analysis_service.compute_course_analysis(course_id)
            st.session_state[key] = [
                kp["knowledge_point"] for kp in stats["knowledge_points"][:30]
            ]
        except Exception:
            st.session_state[key] = []
    return st.session_state[key]


def _on_quick_topic() -> None:
    value = st.session_state.get(_K["quick_topic"])
    if value and value != "— 手动输入 —":
        st.session_state[_K["topic"]] = value


def _render_task_fields(task: str) -> None:
    if task in ("problem_solving", "similar_practice"):
        st.text_area(
            "题目内容（可粘贴）",
            key=_K["problem"],
            height=110,
            placeholder="粘贴题目：题干、选项、已知条件……",
        )
    elif task == "wrong_answer":
        st.text_area(
            "题目内容（可粘贴）",
            key=_K["problem"],
            height=90,
            placeholder="粘贴题目：题干、选项、已知条件……",
        )
        c1, c2 = st.columns(2)
        c1.text_area("你的（错误）答案", key=_K["student_answer"], height=80,
                      placeholder="你当时的解法或答案")
        c2.text_area("正确答案（可选）", key=_K["correct_answer"], height=80,
                      placeholder="若已知正确答案可粘贴，便于定位错误")
    elif task == "exam_review":
        c1, c2 = st.columns(2)
        c1.selectbox("考试类型", _EXAM_TYPES, key=_K["exam_type"])
        c2.text_input("可用复习时间（可选）", key=_K["time"],
                      placeholder="例如：考前 2 周，每天 2 小时")
        st.text_area("薄弱点（可选，逗号分隔）", key=_K["weak"], height=70,
                     placeholder="例如：换元法、分部积分")
    elif task == "formula_explanation":
        st.caption("上方「知识点 / 主题」处请填写公式名称，例如：牛顿-莱布尼茨公式、分部积分公式。")


def _handle_submit(course, session, mode) -> None:
    topic = (st.session_state.get(_K["topic"]) or "").strip()
    question = (st.session_state.get(_K["question"]) or "").strip()
    problem = (st.session_state.get(_K["problem"]) or "").strip()
    student = (st.session_state.get(_K["student_answer"]) or "").strip()
    correct = (st.session_state.get(_K["correct_answer"]) or "").strip()
    weak = (st.session_state.get(_K["weak"]) or "").strip()
    exam_type = (st.session_state.get(_K["exam_type"]) or _EXAM_TYPES[0]).strip()
    time_ = (st.session_state.get(_K["time"]) or "").strip()
    subject = (st.session_state.get(_K["subject"]) or prompts.SUBJECT_TYPES[0]).strip()
    task = task_selector.current_task()

    if not (topic or question or problem or student):
        st.session_state["ait_error"] = "请至少填写「知识点 / 主题」「你的疑问」或「题目内容」中的一项。"
        st.rerun()

    variables = {
        "course_name": course["name"],
        "subject_type": subject,
        "task_type": task,
        "topic": topic,
        "user_question": question,
        "problem_content": problem,
        "student_answer": student,
        "correct_answer": correct,
        "weak_points": [w for w in re.split(r"[,，;；\n]", weak) if w.strip()],
        "exam_type": exam_type,
        "available_time": time_,
    }

    sid = session["id"] if session else None
    if sid is None:
        title = ctx.default_title(variables, task_selector.current_meta())
        new_session = ctx.create_session(course["id"], title, mode)
        sid = new_session["id"]
        state.set_active(course["id"], sid)

    result = service.run(sid, course["id"], task, variables, mode)
    if result.get("ok"):
        if result.get("status") == "fallback":
            st.session_state["ait_warnings"] = result.get("warnings") or []
            st.session_state["ait_flash"] = "模型返回无法解析为结构化内容，已按纯文本展示（见下方）。"
        else:
            st.session_state["ait_flash"] = "已生成教学内容。"
    else:
        st.session_state["ait_error"] = result.get("error") or "生成失败。"

    # 发送后清空「一次性」输入（保留学科与主题便于连续追问）；由下次渲染统一处理
    st.session_state[_CLEAR_FLAG] = True
    st.rerun()


def render(course, session, mode) -> None:
    _ensure_defaults()
    task = task_selector.current_task()
    meta = task_selector.current_meta()

    topics = _known_topics(course["id"])
    if topics:
        options = ["— 手动输入 —"] + topics
        current = st.session_state.get(_K["quick_topic"])
        index = options.index(current) if current in options else 0
        st.selectbox(
            "📌 从课程知识点快速选择（可选）",
            options=options,
            index=index,
            key=_K["quick_topic"],
            on_change=_on_quick_topic,
        )

    with st.container(border=True):
        st.markdown(f"**② 输入问题** · {meta['icon']} {meta['label']}")
        st.caption(meta["description"])
        with st.form("ait_input_form"):
            c1, c2 = st.columns(2)
            c1.selectbox("学科类型", prompts.SUBJECT_TYPES, key=_K["subject"])
            c2.text_input("知识点 / 主题", key=_K["topic"],
                          placeholder="例如：定积分、拉格朗日中值定理、矩阵秩……")
            _render_task_fields(task)
            st.text_area(
                "你的疑问",
                key=_K["question"],
                height=88,
                placeholder="例如：这里为什么积分上限是 1？能再给一个具体例子吗？",
            )
            submitted = st.form_submit_button(
                "🚀 发送问题", type="primary", use_container_width=True
            )
    if submitted:
        _handle_submit(course, session, mode)
