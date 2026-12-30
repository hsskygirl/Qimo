# -*- coding: utf-8 -*-
"""我的课程模块（顶部导航第一项）。

整合：课程列表、创建课程、编辑课程、删除课程、选择当前课程，以及 API 设置入口。
选择课程后写入全局 current_course_id；其余六个模块都依赖该全局课程。
"""
import streamlit as st
from datetime import date, timedelta

from config import BASE_LEVELS
from services import course_service
from ui import api_settings, navbar
from utils.formatting import fmt_number
from utils.validators import validate_course_form, validate_exam_date

_VIEW_KEY = "my_courses_view"  # list | create | settings


def _exam_date_value(course: dict) -> date:
    """编辑课程时考试日期输入框的默认值：优先真实日期，否则用天数推算（未确认）。"""
    raw = (course or {}).get("exam_date")
    if raw:
        try:
            return date.fromisoformat(str(raw))
        except ValueError:
            pass
    days = (course or {}).get("days_until_exam") or 30
    return date.today() + timedelta(days=int(days))


def _remaining_label(course: dict) -> str:
    """课程卡片「距考试」显示：动态计算；未确认/过期分别标注。"""
    if not course.get("exam_date_confirmed"):
        r = course.get("remaining_days")
        return f"{r if r is not None else '—'} 天"
    r = course.get("remaining_days")
    if r is None:
        return "—"
    if r < 0:
        return "已过期"
    return f"{r} 天"


def _current_view() -> str:
    view = st.session_state.get(_VIEW_KEY, "list")
    return view if view in ("list", "create", "settings") else "list"


def _set_view(view: str) -> None:
    st.session_state[_VIEW_KEY] = view


def _validate_edit(name, base_level, exam_date, hours, total, target) -> list:
    errors = []
    if not name or not name.strip():
        errors.append("请填写课程名称。")
    if base_level not in BASE_LEVELS:
        errors.append("请选择基础水平。")
    date_err = validate_exam_date(exam_date)
    if date_err:
        errors.append(date_err)
    if hours is None or hours <= 0:
        errors.append("每日可投入学习时长必须大于 0。")
    if total is None or total <= 0:
        errors.append("试卷总分必须大于 0。")
    if target is None or target < 0:
        errors.append("目标分数不能是负数。")
    elif total is not None and total > 0 and target > total:
        errors.append("目标分数不能超过试卷总分。")
    return errors


@st.dialog("确认删除课程")
def _confirm_delete(course_id: int, name: str) -> None:
    st.warning(f"确定要删除课程「{name}」吗？")
    st.caption("删除后课程信息与已上传的真题 PDF 都会被移除，且无法恢复。")
    if st.button("确认删除", type="primary", key=f"confirm_del_{course_id}"):
        course_service.delete_course(course_id)
        if navbar.get_current_course_id() == course_id:
            navbar.clear_current_course()
        st.session_state["my_courses_flash"] = f"课程「{name}」已删除。"
        _set_view("list")
        st.rerun()


@st.dialog("编辑课程")
def _edit_course_dialog(course: dict) -> None:
    base_index = BASE_LEVELS.index(course["base_level"]) if course["base_level"] in BASE_LEVELS else 0
    with st.form("edit_course_form"):
        name = st.text_input("课程名称 *", value=course["name"])
        base_level = st.radio("基础水平 *", BASE_LEVELS, index=base_index, horizontal=True)
        c1, c2 = st.columns(2)
        exam_date = c1.date_input("考试日期 *", value=_exam_date_value(course))
        hours = c2.number_input(
            "每日可投入学习时长（小时）*",
            min_value=0.5, max_value=24.0, value=float(course["daily_study_hours"]), step=0.5,
        )
        total = c1.number_input("试卷总分 *", min_value=1.0, value=float(course["total_score"]), step=1.0)
        target = c2.number_input("目标分数 *", min_value=0.0, value=float(course["target_score"]), step=1.0)
        submitted = st.form_submit_button("保存修改", type="primary", use_container_width=True)

    if submitted:
        errors = _validate_edit(name, base_level, exam_date, hours, total, target)
        if errors:
            for e in errors:
                st.error(e)
            return
        try:
            days = max(1, course_service.days_until_exam(exam_date) or 1)
            updated = course_service.update_course(
                course["id"], name, base_level, days, hours, total, target,
                exam_date=exam_date,
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"保存失败：{exc}")
            return
        if updated is None:
            st.error("课程不存在或已被删除。")
            return
        st.session_state["my_courses_flash"] = f"课程「{updated['name']}」已更新。"
        _set_view("list")
        st.rerun()


def _render_empty_state() -> None:
    st.write("")
    st.write("")
    left, mid, right = st.columns([1, 2, 1])
    with mid:
        st.markdown("#### 🎓 还没有课程")
        st.caption("创建你的第一门课程，上传历年真题，开始高效复习吧。")
        if st.button("➕ 创建第一门课程", type="primary", use_container_width=True):
            _set_view("create")
            st.rerun()


def _render_card(course: dict, is_current: bool) -> None:
    with st.container(border=True):
        st.markdown(f"**{course['name']}**")
        if is_current:
            st.markdown("🟢 当前课程")
        else:
            st.caption("未选择")
        st.caption(f"基础水平：{course['base_level']}")

        m1, m2 = st.columns(2)
        m1.metric("距考试", _remaining_label(course))
        m2.metric("目标分数", f"{fmt_number(course['target_score'])} / {fmt_number(course['total_score'])}")
        if not course.get("exam_date_confirmed"):
            st.caption("⚠️ 考试日期待确认：请在「编辑」中补录实际考试日期")
        st.caption(f"📄 已上传真题：{course['pdf_count']} 份")

        if is_current:
            st.button("✓ 已选择", key=f"selected_{course['id']}", disabled=True, use_container_width=True)
        else:
            if st.button("选择此课程", key=f"select_{course['id']}", type="primary", use_container_width=True):
                navbar.set_current_course(course["id"])
                st.session_state["my_courses_flash"] = f"已选择课程「{course['name']}」作为当前课程。"
                st.rerun()

        e1, e2 = st.columns(2)
        if e1.button("编辑", key=f"edit_{course['id']}", use_container_width=True):
            _edit_course_dialog(course)
        if e2.button("删除", key=f"del_{course['id']}", use_container_width=True):
            _confirm_delete(course["id"], course["name"])


def _render_list() -> None:
    st.header("我的课程")
    st.caption("集中管理你的复习课程；选择课程后，其余六个模块将读取该课程的数据。")

    flash = st.session_state.pop("my_courses_flash", None)
    if flash:
        st.success(flash)
    if st.session_state.get("flash_success"):
        st.success(st.session_state.pop("flash_success"))

    b1, b2, _ = st.columns([1, 1, 3])
    if b1.button("➕ 创建课程", type="primary", use_container_width=True):
        _set_view("create")
        st.rerun()
    if b2.button("⚙️ API 设置", use_container_width=True):
        _set_view("settings")
        st.rerun()

    courses = course_service.list_courses()
    if not courses:
        _render_empty_state()
        return

    current_id = navbar.get_current_course_id()
    st.write(f"共 **{len(courses)}** 门课程")
    st.write("")

    cols = st.columns(3)
    for idx, course in enumerate(courses):
        with cols[idx % 3]:
            _render_card(course, course["id"] == current_id)


def _render_create() -> None:
    st.header("创建课程")
    st.caption("填写课程信息并上传历年真题（PDF）；创建成功后自动设为当前课程。")
    if st.button("← 返回课程列表"):
        _set_view("list")
        st.rerun()

    with st.form("create_course_form"):
        name = st.text_input("课程名称 *", placeholder="例如：高等数学（上）")
        pdfs = st.file_uploader(
            "上传历年真题（PDF，可多选）*",
            type=["pdf"],
            accept_multiple_files=True,
        )
        if pdfs:
            st.caption(f"已选择 {len(pdfs)} 个文件")
        else:
            st.caption("尚未选择文件")
        base_level = st.radio("基础水平 *", BASE_LEVELS, horizontal=True)
        c1, c2 = st.columns(2)
        exam_date = c1.date_input("考试日期 *", value=date.today() + timedelta(days=30))
        hours = c2.number_input("每日可投入学习时长（小时）*", min_value=0.5, max_value=24.0, value=2.0, step=0.5)
        total = c1.number_input("试卷总分 *", min_value=1.0, value=100.0, step=1.0)
        target = c2.number_input("目标分数 *", min_value=0.0, value=80.0, step=1.0)
        submitted = st.form_submit_button("创建课程", type="primary", use_container_width=True)

    if submitted:
        errors = []
        date_err = validate_exam_date(exam_date)
        if date_err:
            errors.append(date_err)
        days = max(1, course_service.days_until_exam(exam_date) or 1)
        errors += validate_course_form(name, pdfs, base_level, days, hours, total, target)
        if errors:
            for e in errors:
                st.error(e)
            return
        try:
            course = course_service.create_course(
                name, base_level, days, hours, total, target, pdfs, exam_date=exam_date
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"创建失败：{exc}")
        else:
            navbar.set_current_course(course["id"])
            st.session_state["my_courses_flash"] = f"课程「{course['name']}」创建成功，已设为当前课程。"
            _set_view("list")
            st.rerun()


def _render_settings() -> None:
    if st.button("← 返回我的课程"):
        _set_view("list")
        st.rerun()
    api_settings.render()


def render() -> None:
    """渲染我的课程模块（按内部视图分发）。"""
    view = _current_view()
    if view == "create":
        _render_create()
    elif view == "settings":
        _render_settings()
    else:
        _render_list()
