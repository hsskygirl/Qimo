# -*- coding: utf-8 -*-
"""AI 教学模块 · 教学任务选择组件（七种任务入口）。"""
import streamlit as st

from services import ai_teaching_prompts as prompts

_TASK_KEY = "ait_task"
_TASK_IDS = [t["id"] for t in prompts.TASKS]


def current_task() -> str:
    t = st.session_state.get(_TASK_KEY)
    return t if t in _TASK_IDS else _TASK_IDS[0]


def current_meta() -> dict:
    return prompts.task_meta(current_task())


def render() -> None:
    st.markdown("**① 选择教学任务**")
    cols = st.columns(4)
    for i, task in enumerate(prompts.TASKS):
        col = cols[i % 4]
        active = current_task() == task["id"]
        if col.button(
            f"{task['icon']} {task['label']}",
            key=f"ait_task_{task['id']}",
            type="primary" if active else "secondary",
            use_container_width=True,
            help=task["description"],
        ):
            st.session_state[_TASK_KEY] = task["id"]
            st.rerun()
