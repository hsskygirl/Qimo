# -*- coding: utf-8 -*-
"""
期末通 · AI 期末复习助手
程序入口：负责页面配置、初始化与顶部导航路由。

架构：
- 顶部横向导航固定六个模块（我的课程 / PDF解析 / 考情分析 / 复习计划 /
  AI教学 / 考前速记），始终显示；
- 全局当前课程统一保存在 st.session_state.current_course_id；
- 每轮只渲染一个模块到唯一的内容宿主中，避免旧模块内容残留叠加。
"""
import streamlit as st

# 页面全局配置（必须是第一个 Streamlit 命令）
st.set_page_config(
    page_title="期末通 · AI 期末复习助手",
    page_icon="📚",
    layout="wide",
    initial_sidebar_state="collapsed",
)

import config
import database
from ui import ai_teaching, exam_analysis, my_courses, navbar, pdf_parse, quick_memory, review_plan

# 初始化目录与数据库
config.ensure_dirs()
database.init_db()

# 初始化会话状态
if "page" not in st.session_state:
    st.session_state.page = "my_courses"
if "current_course_id" not in st.session_state:
    st.session_state.current_course_id = None

# 顶部导航栏始终渲染（位于内容宿主之外，不随模块切换消失）
navbar.render()


def _render_module(page: str) -> None:
    """只渲染当前模块对应的一个模块；每次只输出一个模块。"""
    if page == "my_courses":
        my_courses.render()
    elif page == "pdf_parse":
        pdf_parse.render()
    elif page == "exam_analysis":
        exam_analysis.render()
    elif page == "review_plan":
        review_plan.render()
    elif page == "ai_teaching":
        ai_teaching.render()
    elif page == "quick_memory":
        quick_memory.render()
    else:
        my_courses.render()


# 页面主体统一挂载到同一个可替换宿主中：
# 每轮在固定位置重新创建空占位，只把当前模块写进它的子树；切换模块时旧内容
# 随宿主一起被替换，不再作为新的根级兄弟累积。
page_host = st.empty()
with page_host.container():
    _render_module(navbar.current_page())
