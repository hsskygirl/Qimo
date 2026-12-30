# -*- coding: utf-8 -*-
"""AI 教学模块 · 会话状态键与读写助手（供页面内各组件共享，避免循环依赖）。"""
import streamlit as st

# 各课程当前「激活会话」的映射：course_id -> session_id（None 表示无当前会话）
ACTIVE_SESSIONS_KEY = "ait_active_sessions"

# 显式「新对话」标记：由「新对话 / 删除」按钮写入，页面渲染开始时消费一次，
# 用于阻止 _ensure_session 的自动恢复逻辑。
NEW_CONVERSATION_KEY = "ait_new_conversation"


def get_active(course_id):
    """返回当前课程的激活会话 ID；无则返回 None。"""
    return (st.session_state.get(ACTIVE_SESSIONS_KEY) or {}).get(course_id)


def set_active(course_id, value) -> None:
    d = dict(st.session_state.get(ACTIVE_SESSIONS_KEY) or {})
    if value is None:
        d.pop(course_id, None)
    else:
        d[course_id] = value
    st.session_state[ACTIVE_SESSIONS_KEY] = d


def mark_new_conversation() -> None:
    st.session_state[NEW_CONVERSATION_KEY] = True


def consume_new_conversation() -> bool:
    return bool(st.session_state.pop(NEW_CONVERSATION_KEY, False))
