# -*- coding: utf-8 -*-
"""AI 教学模块 · 页面入口（布局编排，不承载业务逻辑）。

- 未选择课程时显示空状态；
- 运行模式（演示 Mock / 真实 API）明确标注，二者严格区分；
- 会话随课程隔离；进入时自动恢复最近对话，支持新对话 / 切换 / 删除；
- 页面 = 任务选择 + 用户输入 + 对话展示 + 历史面板，组件职责分离。
"""
import streamlit as st

from services import ai_teaching_context as ctx, api_settings_service
from ui import navbar, placeholder
from ui.ai_teaching import chat_view, history_panel, input_panel, state, task_selector


def _flash() -> None:
    for key, fn in (("ait_flash", st.success), ("ait_error", st.error)):
        val = st.session_state.pop(key, None)
        if val:
            fn(val)
    warns = st.session_state.pop("ait_warnings", None)
    if warns:
        with st.expander("⚠️ 提示与数据局限", expanded=True):
            for w in warns:
                st.markdown(f"- {w}")


def _ensure_session(course):
    """返回当前课程的激活会话（dict 或 None）。

    - 显式「新对话」→ 返回 None（不自动恢复）；
    - 有激活会话且仍有效 → 返回它；
    - 首次进入（无激活）→ 自动恢复最近一次对话。
    """
    if state.consume_new_conversation():
        return None
    raw = state.get_active(course["id"])
    if raw is not None:
        session = ctx.get_session(raw, course["id"])
        if session is not None:
            return session
    sessions = ctx.list_sessions(course["id"])
    if sessions:
        session = ctx.get_session(sessions[0]["id"], course["id"])
        state.set_active(course["id"], session["id"])
        return session
    return None


def _render_mode_selector() -> str:
    configured = api_settings_service.is_configured()
    prev = st.session_state.get("ait_mode", "mock")
    chosen = st.radio(
        "运行模式",
        ["🟡 演示模式（Mock）", "🟢 真实 API"],
        horizontal=True,
        index=1 if prev == "real" else 0,
        key="ait_mode_radio",
    )
    mode = "real" if str(chosen).startswith("🟢") else "mock"
    st.session_state["ait_mode"] = mode
    if mode == "real" and not configured:
        st.warning(
            "尚未配置 API，真实 API 模式暂时不可用。请到「我的课程 → API 设置」配置后重试，"
            "或继续使用演示模式。"
        )
    return mode


def _render_header(course, mode) -> None:
    st.header("AI教学")
    c1, c2 = st.columns([3, 1])
    c1.caption(f"当前课程：{course['name']} · 围绕薄弱知识点进行个性化讲解与练习")
    badge = "🟡 演示模式（Mock）" if mode == "mock" else "🟢 真实 API"
    c2.markdown(f"**{badge}**")
    c2.caption("Mock 使用内置示例，未调用真实 AI")


def render() -> None:
    course = navbar.get_current_course()
    if course is None:
        placeholder.render_no_course("AI教学")
        return

    _flash()
    mode = _render_mode_selector()
    session = _ensure_session(course)

    _render_header(course, mode)
    history_panel.render(course, session)
    task_selector.render()
    input_panel.render(course, session, mode)
    chat_view.render(session, course)
