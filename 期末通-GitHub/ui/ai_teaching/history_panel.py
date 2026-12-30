# -*- coding: utf-8 -*-
"""AI 教学模块 · 历史对话面板（新对话 / 删除 / 切换 / 最近学习记录）。"""
import streamlit as st

from services import ai_teaching_context as ctx
from ui.ai_teaching import state


@st.dialog("确认删除对话")
def _delete_dialog(course_id, session_id, title) -> None:
    st.warning(f"确定删除对话「{title}」吗？该对话的全部消息将被删除，且无法恢复。")
    if st.button("确认删除", type="primary", key=f"ait_del_ok_{session_id}"):
        ctx.delete_session(session_id, course_id)
        state.set_active(course_id, None)
        state.mark_new_conversation()
        st.rerun()


def _start_new(course_id) -> None:
    state.set_active(course_id, None)
    state.mark_new_conversation()
    st.rerun()


def render(course, session) -> None:
    sessions = ctx.list_sessions(course["id"])

    c1, c2 = st.columns([1, 3])
    if c1.button("➕ 新对话", use_container_width=True, key="ait_new_chat"):
        _start_new(course["id"])
    if session:
        if c2.button("🗑 删除当前对话", key="ait_del_chat"):
            _delete_dialog(course["id"], session["id"], session["title"])
        st.caption(f"当前对话：**{session['title']}**")
    else:
        c2.caption("当前对话：新对话（尚未发送消息）")

    if sessions:
        with st.expander(f"📜 历史对话（{len(sessions)}）", expanded=(session is None)):
            for s in sessions:
                if session and s["id"] == session["id"]:
                    st.markdown(f"▶ **{s['title']}** · {s['message_count']} 条（当前）")
                else:
                    label = (
                        f"📄 {s['title']} · {s['message_count']} 条 · "
                        f"{s.get('last_activity') or s['created_at']}"
                    )
                    if st.button(label, key=f"ait_load_{s['id']}"):
                        state.set_active(course["id"], s["id"])
                        st.rerun()
