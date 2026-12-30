# -*- coding: utf-8 -*-
"""
顶部导航栏 + 全局当前课程状态管理。

- 顶部横向导航固定包含六个功能模块（顺序不可更改，始终显示）；
- 全局当前课程统一保存在 st.session_state.current_course_id；
- 仅「我的课程」模块负责设置 / 清除当前课程，其余六个模块只读取；
- 导航状态统一保存在普通键 st.session_state.page 中，顶部 pills 控件
  使用独立 key，避免在回调里给已实例化控件 key 赋值。
"""
import streamlit as st

from services import course_service

# 六个模块：(页面键, 展示标签)。顺序即顶部导航展示顺序，不可更改。
# 「模拟试卷」模块已按需求移除，不再保留入口。
NAV_ITEMS = [
    ("my_courses", "📖 我的课程"),
    ("pdf_parse", "📄 PDF解析"),
    ("exam_analysis", "🔍 考情分析"),
    ("review_plan", "🗓️ 复习计划"),
    ("ai_teaching", "🤖 AI教学"),
    ("quick_memory", "⚡ 考前速记"),
]

_PAGE_BY_LABEL = {label: key for key, label in NAV_ITEMS}
_LABEL_BY_PAGE = {key: label for key, label in NAV_ITEMS}
_DEFAULT_PAGE = "my_courses"

# pills 控件 key（与普通键 page 分离）
_NAV_WIDGET_KEY = "top_nav"


def current_page() -> str:
    """返回当前页面键，非法值回退到「我的课程」。"""
    page = st.session_state.get("page", _DEFAULT_PAGE)
    return page if page in _LABEL_BY_PAGE else _DEFAULT_PAGE


def get_current_course_id():
    """读取全局当前课程 ID（六个数据模块统一通过它读取课程）。"""
    return st.session_state.get("current_course_id")


def get_current_course():
    """读取全局当前课程；未选择或课程已被删除时返回 None。"""
    course_id = get_current_course_id()
    if not course_id:
        return None
    return course_service.get_course(course_id)


def set_current_course(course_id) -> None:
    """设置全局当前课程（仅「我的课程」模块调用）。"""
    st.session_state.current_course_id = course_id


def clear_current_course() -> None:
    """清除全局当前课程。"""
    st.session_state.current_course_id = None


def go_to(page: str) -> None:
    """切换到指定模块：只写普通键 page 并立即 rerun。"""
    st.session_state.page = page
    st.rerun()


def _on_nav_change() -> None:
    """点击顶部 pills 后，把选中标签同步到普通键 page。"""
    selected_label = st.session_state.get(_NAV_WIDGET_KEY)
    page = _PAGE_BY_LABEL.get(selected_label)
    if page is not None:
        st.session_state.page = page


def render() -> None:
    """渲染顶部横向导航栏（始终显示，位于内容宿主之外）。"""
    page = current_page()
    current_label = _LABEL_BY_PAGE[page]

    # 保证 pills 控件值跟随权威的 page（例如外部直接设置 page 时也保持一致）。
    if st.session_state.get(_NAV_WIDGET_KEY) != current_label:
        st.session_state[_NAV_WIDGET_KEY] = current_label

    st.markdown("### 📚 期末通 · AI 期末复习助手")
    st.pills(
        "模块导航",
        options=[label for _, label in NAV_ITEMS],
        key=_NAV_WIDGET_KEY,
        on_change=_on_nav_change,
        label_visibility="collapsed",
    )

    course = get_current_course()
    if course is not None:
        st.caption(f"当前课程：{course['name']}")
    else:
        st.caption("当前课程：未选择（请在「我的课程」中选择）")
    st.divider()

