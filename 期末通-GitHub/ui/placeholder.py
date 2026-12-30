# -*- coding: utf-8 -*-
"""「未选择课程」空状态（原占位模块已全部替换为真实页面，不再有占位入口）。"""
import streamlit as st

from ui import navbar


def render_no_course(module_title: str) -> None:
    """六个数据模块在未选择课程时的统一空状态（不访问课程、不调用 AI）。"""
    st.header(module_title)
    st.info(f"尚未选择课程。请先到「我的课程」选择一门课程，再使用「{module_title}」。")
    if st.button("前往「我的课程」选择课程"):
        navbar.go_to("my_courses")
