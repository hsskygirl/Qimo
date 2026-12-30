# -*- coding: utf-8 -*-
"""AI 教学模块 · 对话展示组件（用户气泡 + 结构化教学内容）。"""
import json

import streamlit as st

from services import ai_teaching_context as ctx
from ui.ai_teaching import content_views
from utils import markdown_latex as ml


def _parse(value):
    if not value:
        return None
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return None


def _user_summary(user_input: dict) -> None:
    if not isinstance(user_input, dict):
        return
    label = str(user_input.get("task_label") or "").strip()
    subject = str(user_input.get("subject_type") or "").strip()
    if label or subject:
        st.caption(" · ".join(p for p in (label, subject) if p))
    topic = str(user_input.get("topic") or "").strip()
    if topic:
        ml.render_markdown(f"**主题**：{topic}")
    problem = str(user_input.get("problem_content") or "").strip()
    if problem:
        st.markdown("**题目**")
        ml.render_markdown(problem)
    question = str(user_input.get("user_question") or "").strip()
    if question:
        ml.render_markdown(question)


def _mode_badge(mode) -> str:
    return "🟡 演示模式" if mode != "real" else "🟢 真实 API"


def _render_message(msg: dict) -> None:
    role = msg.get("role")
    if role == "user":
        with st.chat_message("user"):
            _user_summary(_parse(msg.get("user_input_json")))
        return

    with st.chat_message("assistant", avatar="🎓"):
        status = msg.get("status") or "success"
        task_type = msg.get("task_type")
        content = _parse(msg.get("content_json"))
        if status == "error":
            st.error(msg.get("error_message") or "生成失败，请重试。")
        elif status == "fallback":
            st.warning("模型返回无法解析为结构化内容，已按纯文本安全展示。")
            ml.render_plain_text(msg.get("raw_text") or "")
        else:
            metadata = content.get("metadata") if isinstance(content, dict) else None
            content_views.render_content(task_type, content.get("content") if isinstance(content, dict) else None, metadata)
        st.caption(f"{_mode_badge(msg.get('mode'))} · {msg.get('created_at') or ''}")


def render_welcome(course) -> None:
    with st.container(border=True):
        st.markdown("### 👋 你好，我是你的 AI 教学助手")
        st.markdown(
            f"当前课程：**{course['name']}**。选择上方教学任务、填写主题或题目，即可开始学习。"
        )
        st.caption(
            "支持七种任务：📖 知识点讲解 · 🧮 题目解析 · 🧾 公式讲解 · ❌ 错题辅导 · "
            "🔁 举一反三 · 📅 考前复习 · 💬 连续追问。回答支持 Markdown 与 LaTeX 数学公式。"
        )


def render(session, course) -> None:
    if session is None:
        render_welcome(course)
        return
    messages = ctx.list_messages(session["id"], course["id"])
    if not messages:
        render_welcome(course)
        return
    st.markdown("**③ 教学对话**")
    for msg in messages:
        _render_message(msg)
