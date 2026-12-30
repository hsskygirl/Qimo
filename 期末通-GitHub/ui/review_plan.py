# -*- coding: utf-8 -*-
"""
复习计划页面（第四模块）。

- 未选择课程时显示空状态；所有数据严格绑定当前课程；
- 首页展示当前课程计划列表（可切换/新建）；
- 计划详情：指标、进度、今日/未来任务、按日期分组的任务卡片；
- AI 生成（用户主动触发）→ 草稿版本预览 → 用户确认后启用；
- 任务编辑/完成/删除独立持久化；版本历史可查看与切换。
"""
import streamlit as st
from datetime import date, timedelta

from services import course_service, question_service, review_plan_ai, review_plan_service as rps
from ui import navbar, placeholder
from utils.validators import validate_exam_date

_VIEW_KEY = "review_plan_view"  # list | create | plan
_SELECTED_KEY = "review_plan_selected_id"
_PREVIEW_KEY = "review_plan_preview_version_id"
_GENERATING_KEY = "review_plan_generating"

PREFERENCE_OPTIONS = [
    "优先复习高频考点",
    "优先查漏补缺",
    "按知识点章节顺序复习",
    "增加历年真题练习",
    "均衡安排知识学习和刷题",
]


def _view() -> str:
    v = st.session_state.get(_VIEW_KEY, "list")
    return v if v in ("list", "create", "plan") else "list"


def _set_view(v: str) -> None:
    st.session_state[_VIEW_KEY] = v


def _date_from_iso(value):
    if not value:
        return date.today()
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return date.today()


def _course_exam_date_default(course: dict) -> date:
    raw = course.get("exam_date")
    if raw:
        try:
            return date.fromisoformat(str(raw))
        except ValueError:
            pass
    days = course.get("days_until_exam") or 30
    return date.today() + timedelta(days=int(days))


def _daily_minutes_default(course: dict) -> int:
    hours = float(course.get("daily_study_hours") or 2)
    minutes = int(round(hours * 60))
    minutes = max(30, min(1440, (minutes // 30) * 30))
    return minutes


def _status_label(status: str) -> str:
    return rps.STATUS_LABELS.get(status, status)


def _flash() -> None:
    for key in ("review_plan_flash", "review_plan_error"):
        val = st.session_state.pop(key, None)
        if val:
            (st.success if key == "review_plan_flash" else st.error)(val)
    warns = st.session_state.pop("review_plan_warnings", None)
    if warns:
        with st.expander("⚠️ 提示与数据局限", expanded=True):
            for w in warns:
                st.markdown(f"- {w}")


def _on_toggle_task(task_id, course_id) -> None:
    done = bool(st.session_state.get(f"task_done_{task_id}"))
    try:
        rps.set_task_completed(task_id, course_id, done)
        st.session_state["review_plan_flash"] = "任务状态已更新。"
    except Exception as exc:  # noqa: BLE001
        st.session_state["review_plan_error"] = f"更新任务状态失败：{exc}"


def _run_generate(plan_id, course_id) -> None:
    if st.session_state.get(_GENERATING_KEY):
        return
    st.session_state[_GENERATING_KEY] = True
    with st.spinner("AI 正在生成复习计划，复杂计划可能需要 1～10 分钟，请勿重复点击或关闭页面。"):
        result = review_plan_ai.generate_and_save(course_id, plan_id)
    st.session_state[_GENERATING_KEY] = False
    if result.get("ok"):
        st.session_state[_PREVIEW_KEY] = result["version"]["id"]
        st.session_state["review_plan_flash"] = "已生成计划草稿，请预览后确认启用（不会自动切换当前版本）。"
    else:
        st.session_state["review_plan_error"] = result.get("error") or "生成失败。"
    if result.get("warnings"):
        st.session_state["review_plan_warnings"] = result["warnings"]


@st.dialog("重新生成计划")
def _confirm_regenerate_dialog(plan_id, course_id) -> None:
    st.warning(
        "重新生成将**保留当前版本及其完成/编辑记录为历史**，并生成一个新版本（草稿）。"
        "只有你确认启用后才会切换当前版本。"
    )
    c1, c2 = st.columns(2)
    if c1.button("确认重新生成", type="primary", key=f"regen_ok_{plan_id}"):
        _run_generate(plan_id, course_id)
        st.rerun()
    if c2.button("取消", key=f"regen_cancel_{plan_id}"):
        st.rerun()


@st.dialog("确认删除计划")
def _delete_plan_dialog(plan_id, course_id, name) -> None:
    st.warning(f"确定删除计划「{name}」吗？该计划的所有任务与历史版本都将被删除，且无法恢复。")
    if st.button("确认删除", type="primary", key=f"del_plan_ok_{plan_id}"):
        rps.delete_plan(plan_id, course_id)
        if st.session_state.get(_SELECTED_KEY) == plan_id:
            st.session_state.pop(_SELECTED_KEY, None)
        st.session_state.pop(_PREVIEW_KEY, None)
        st.session_state["review_plan_flash"] = f"计划「{name}」已删除。"
        st.rerun()


@st.dialog("确认删除任务")
def _delete_task_dialog(plan_id, task_id, course_id, title) -> None:
    st.warning(f"确定删除任务「{title}」吗？")
    if st.button("确认删除", type="primary", key=f"del_task_ok_{task_id}"):
        rps.delete_task(task_id, course_id)
        rps.recompute_day_indices(plan_id, None, course_id)
        st.session_state["review_plan_flash"] = "任务已删除。"
        st.rerun()


@st.dialog("编辑计划")
def _edit_plan_dialog(plan_id, course_id) -> None:
    plan = rps.get_plan(plan_id, course_id)
    if plan is None:
        st.error("计划不存在。")
        return
    with st.form("edit_plan_form"):
        name = st.text_input("计划名称 *", value=plan["name"])
        exam_date = st.date_input("考试日期 *", value=_date_from_iso(plan["exam_date"]))
        daily = st.number_input(
            "每天复习时长（分钟）*", min_value=30, max_value=1440, step=30,
            value=int(plan["daily_minutes"]),
        )
        submitted = st.form_submit_button("保存修改", type="primary")
    if submitted:
        err = validate_exam_date(exam_date)
        if not err and exam_date <= date.today():
            err = "考试日期必须晚于今天。"
        if err:
            st.error(err)
            return
        if not name or not name.strip():
            st.error("请填写计划名称。")
            return
        try:
            rps.update_plan(
                plan_id, course_id, name=name, exam_date=exam_date.isoformat(),
                daily_minutes=int(daily),
            )
            st.session_state["review_plan_flash"] = "计划已更新。"
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error(f"保存失败：{exc}")


@st.dialog("手动添加任务")
def _add_task_dialog(plan_id, course_id) -> None:
    plan = rps.get_plan(plan_id, course_id)
    if plan is None:
        st.error("计划不存在。")
        return
    kp_names = review_plan_ai.list_course_kp_names(course_id)
    qopts = review_plan_ai.list_course_question_options(course_id)
    with st.form("add_task_form"):
        task_date = st.date_input("日期 *", value=_date_from_iso(plan["start_date"]))
        title = st.text_input("复习主题 *")
        goal = st.text_input("复习目标")
        dur = st.number_input("建议时长（分钟）", min_value=5, max_value=1440, step=5, value=30)
        content = st.text_area("具体复习内容（Markdown，可用 LaTeX）")
        method = st.text_area("复习方法/注意事项")
        sel_kps = st.multiselect("关联知识点", options=kp_names) if kp_names else None
        sel_q = st.multiselect("推荐练习题", options=[lbl for _, lbl in qopts]) if qopts else None
        submitted = st.form_submit_button("添加任务", type="primary")
    if submitted:
        if not title or not title.strip():
            st.error("请填写复习主题。")
            return
        try:
            kp_refs = review_plan_ai.map_kp_names(sel_kps or [], course_id)
            qids = [qid for qid, lbl in qopts if lbl in (sel_q or [])]
            rps.create_task(
                plan_id, course_id, planned_date=task_date.isoformat(),
                title=title.strip(), goal=goal or None, duration_minutes=int(dur),
                content=content or None, method=method or None,
                knowledge_points=kp_refs, question_ids=qids,
            )
            rps.recompute_day_indices(plan_id, None, course_id)
            st.session_state["review_plan_flash"] = "任务已添加。"
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error(f"添加失败：{exc}")


@st.dialog("编辑任务")
def _edit_task_dialog(plan_id, task_id, course_id) -> None:
    task = rps.get_task(task_id, course_id)
    if task is None:
        st.error("任务不存在。")
        return
    kp_names = review_plan_ai.list_course_kp_names(course_id)
    qopts = review_plan_ai.list_course_question_options(course_id)
    cur_kp_names = [kp["name"] for kp in task.get("knowledge_points") or []]
    cur_qids = set(task.get("question_ids") or [])
    cur_q_labels = [lbl for qid, lbl in qopts if qid in cur_qids]
    with st.form("edit_task_form"):
        task_date = st.date_input("日期 *", value=_date_from_iso(task["planned_date"]))
        title = st.text_input("复习主题 *", value=task["title"])
        goal = st.text_input("复习目标", value=task.get("goal") or "")
        dur = st.number_input("建议时长（分钟）", min_value=5, max_value=1440, step=5,
                              value=int(task["duration_minutes"]))
        content = st.text_area("具体复习内容（Markdown）", value=task.get("content") or "")
        method = st.text_area("复习方法/注意事项", value=task.get("method") or "")
        sel_kps = st.multiselect("关联知识点", options=kp_names,
                                 default=[n for n in cur_kp_names if n in kp_names]) if kp_names else None
        sel_q = st.multiselect("推荐练习题", options=[lbl for _, lbl in qopts],
                               default=cur_q_labels) if qopts else None
        submitted = st.form_submit_button("保存修改", type="primary")
    if submitted:
        if not title or not title.strip():
            st.error("请填写复习主题。")
            return
        try:
            kp_refs = review_plan_ai.map_kp_names(sel_kps or [], course_id)
            qids = [qid for qid, lbl in qopts if lbl in (sel_q or [])]
            rps.update_task(
                task_id, course_id, planned_date=task_date.isoformat(), title=title.strip(),
                goal=goal or None, duration_minutes=int(dur), content=content or None,
                method=method or None, knowledge_points=kp_refs, question_ids=qids,
            )
            rps.recompute_day_indices(plan_id, None, course_id)
            st.session_state["review_plan_flash"] = "任务已更新（AI 原始建议仍保留可对比）。"
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error(f"保存失败：{exc}")


def _render_kp_refs(task, course_id) -> None:
    refs = rps.resolve_kp_refs(task.get("knowledge_points") or [], course_id)
    if not refs:
        st.caption("对应知识点：—")
        return
    parts = []
    for r in refs:
        suffix = "（原关联已失效）" if r.get("stale") else ""
        mark = "✓" if r.get("verified") else ""
        parts.append(f"**{r['name']}**{mark}{suffix}")
    st.markdown("对应知识点：" + "、".join(parts))


def _render_question_refs(task) -> None:
    qids = task.get("question_ids") or []
    if not qids:
        st.caption("推荐练习题：—")
        return
    st.markdown("**推荐练习题**")
    for qid in qids:
        q = question_service.get_question(qid)
        if q is None:
            st.caption(f"- 题目 #{qid}（已失效/不存在）")
            continue
        kps = [kp["knowledge_point"] for kp in question_service.get_knowledge_points(qid)]
        head = f"- #{qid} · {q.get('question_type') or '未知'} · 题号 {q.get('question_no') or '—'}"
        if kps:
            head += f" · 知识点：{'、'.join(kps[:4])}"
        st.caption(head)
        with st.expander(f"查看题干 #{qid}"):
            st.markdown(q.get("stem") or "（无题干）")


def _render_task_card(task, course_id, plan, interactive: bool) -> None:
    with st.container(border=True):
        header = f"**{task['title']}**"
        if task.get("is_completed"):
            header = f"✅ {header}"
        st.markdown(header)
        meta = [f"⏱ {task['duration_minutes']} 分钟"]
        if task.get("goal"):
            meta.append(f"🎯 {task['goal']}")
        st.caption(" · ".join(meta))
        _render_kp_refs(task, course_id)
        if task.get("content"):
            with st.expander("具体复习内容", expanded=False):
                st.markdown(task["content"])
        if task.get("method"):
            with st.expander("复习方法/注意事项", expanded=False):
                st.markdown(task["method"])
        _render_question_refs(task)

        if task.get("user_modified") and task.get("ai_snapshot"):
            with st.expander("对比 AI 原始建议", expanded=False):
                snap = task["ai_snapshot"]
                st.caption(f"AI 原始时长：{snap.get('duration_minutes')} 分钟")
                if snap.get("title") != task["title"]:
                    st.caption(f"AI 原始主题：{snap.get('title')}")
                st.markdown("AI 原始内容：")
                st.markdown(snap.get("content") or "（无）")

        if interactive:
            st.checkbox(
                "已完成", value=bool(task["is_completed"]),
                key=f"task_done_{task['id']}",
                on_change=_on_toggle_task, args=(task["id"], course_id),
            )
            b1, b2 = st.columns(2)
            if b1.button("编辑", key=f"edit_task_{task['id']}"):
                _edit_task_dialog(plan["id"], task["id"], course_id)
            if b2.button("删除", key=f"del_task_{task['id']}"):
                _delete_task_dialog(plan["id"], task["id"], course_id, task["title"])


def _render_tasks_grouped(tasks, course_id, plan, interactive: bool) -> None:
    if not tasks:
        st.info("暂无任务。点击「AI 生成复习计划」或「手动添加任务」。")
        return
    by_date = {}
    for t in tasks:
        by_date.setdefault(t["planned_date"], []).append(t)
    ordered = sorted(by_date.keys())
    rank = {ds: i + 1 for i, ds in enumerate(ordered)}
    for ds in ordered:
        group = by_date[ds]
        total_min = sum(t["duration_minutes"] for t in group)
        done = sum(1 for t in group if t["is_completed"])
        st.markdown(f"### 📅 第 {rank[ds]} 天 · {ds}（{done}/{len(group)} 项 · 共 {total_min} 分钟）")
        for t in group:
            _render_task_card(t, course_id, plan, interactive)


def _render_preview(plan, course_id) -> None:
    vid = st.session_state.get(_PREVIEW_KEY)
    if not vid:
        return
    version = rps.get_version(vid, course_id)
    if version is None or int(version["plan_id"]) != int(plan["id"]):
        st.session_state.pop(_PREVIEW_KEY, None)
        return
    tasks = rps.list_tasks(plan["id"], vid, course_id)
    st.divider()
    st.subheader(f"📋 计划草稿预览（版本 {version['version_no']}，尚未启用）")
    st.caption(f"生成时间：{version['created_at']} · 任务数：{len(tasks)} · 模型：{version.get('model') or '未知'}")
    if version.get("note"):
        with st.expander("生成依据与数据局限", expanded=True):
            for line in (version["note"] or "").split("；"):
                if line.strip():
                    st.markdown(f"- {line.strip()}")
    _render_tasks_grouped(tasks, course_id, plan, interactive=False)
    c1, c2 = st.columns([1, 2])
    if c1.button("✅ 启用此版本", type="primary", key=f"activate_{vid}"):
        try:
            rps.activate_version(plan["id"], vid, course_id)
            st.session_state.pop(_PREVIEW_KEY, None)
            st.session_state["review_plan_flash"] = f"已启用版本 {version['version_no']}。"
        except Exception as exc:  # noqa: BLE001
            st.session_state["review_plan_error"] = f"启用失败：{exc}"
        st.rerun()
    if c2.button("放弃预览", key=f"discard_{vid}"):
        st.session_state.pop(_PREVIEW_KEY, None)
        st.rerun()


def _render_versions(plan, course_id) -> None:
    versions = rps.list_versions(plan["id"], course_id)
    if not versions:
        return
    with st.expander(f"历史版本（{len(versions)} 个）", expanded=False):
        for v in versions:
            badge = {
                rps.VERSION_STATUS_ACTIVE: "🟢 当前",
                rps.VERSION_STATUS_DRAFT: "📝 草稿",
                rps.VERSION_STATUS_SUPERSEDED: "⚪ 历史",
            }.get(v["status"], v["status"])
            line = f"版本 {v['version_no']} · {badge} · {v['created_at']} · {v['task_count']} 项"
            if v.get("source") == rps.VERSION_SOURCE_REGENERATE:
                line += " · 重新生成"
            st.caption(line)
            if v["status"] != rps.VERSION_STATUS_ACTIVE:
                c1, c2 = st.columns(2)
                if c1.button("预览", key=f"ver_preview_{v['id']}"):
                    st.session_state[_PREVIEW_KEY] = v["id"]
                    st.rerun()
                if c2.button("启用此版本", key=f"ver_activate_{v['id']}"):
                    try:
                        rps.activate_version(plan["id"], v["id"], course_id)
                        st.session_state.pop(_PREVIEW_KEY, None)
                        st.session_state["review_plan_flash"] = f"已切换至版本 {v['version_no']}。"
                    except Exception as exc:  # noqa: BLE001
                        st.session_state["review_plan_error"] = f"切换失败：{exc}"
                    st.rerun()


def _render_plan(plan, course_id) -> None:
    st.header("复习计划")
    plans = rps.list_plans(course_id)
    names = [p["name"] for p in plans]
    cur_idx = next((i for i, p in enumerate(plans) if p["id"] == plan["id"]), 0)
    selected_name = st.selectbox(
        "切换计划", options=names, index=cur_idx,
        key="review_plan_switch",
    )
    selected = next((p for p in plans if p["name"] == selected_name), plan)
    if int(selected["id"]) != int(plan["id"]):
        st.session_state[_SELECTED_KEY] = selected["id"]
        st.session_state.pop(_PREVIEW_KEY, None)
        st.rerun()

    st.caption(f"当前课程：{course_service.get_course(course_id)['name']} · 状态：{_status_label(plan['status'])}")

    # 指标
    tasks = rps.list_tasks(plan["id"], None, course_id)
    summary = rps.summarize_tasks(tasks)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("每天投入时间", f"{plan['daily_minutes']} 分钟")
    c2.metric("总任务数", summary["total"])
    c3.metric("已完成", summary["completed"])
    c4.metric("完成进度", f"{summary['progress'] * 100:.0f}%")
    st.progress(summary["progress"])

    # 操作
    b1, b2, b3, b4 = st.columns(4)
    has_current = bool(plan.get("current_version_id"))
    if b1.button(
        "🤖 重新生成计划" if has_current else "🤖 AI 生成复习计划",
        type="primary", disabled=bool(st.session_state.get(_GENERATING_KEY)),
    ):
        if has_current:
            _confirm_regenerate_dialog(plan["id"], course_id)
        else:
            _run_generate(plan["id"], course_id)
            st.rerun()
    if b2.button("编辑计划"):
        _edit_plan_dialog(plan["id"], course_id)
    if b3.button("手动添加任务"):
        _add_task_dialog(plan["id"], course_id)
    if b4.button("删除计划"):
        _delete_plan_dialog(plan["id"], course_id, plan["name"])

    _render_preview(plan, course_id)

    if not has_current and not st.session_state.get(_PREVIEW_KEY):
        st.info("该计划还没有任务。点击上方「AI 生成复习计划」生成，或「手动添加任务」。")
        return

    # 今日 / 未来预览
    if summary["today_tasks"]:
        st.subheader("📌 今日复习任务")
        for t in summary["today_tasks"]:
            done = "✅" if t["is_completed"] else "⬜"
            st.markdown(f"- {done} **{t['title']}**（{t['duration_minutes']} 分钟）")
    upcoming = summary["upcoming_tasks"]
    if upcoming:
        st.subheader("🔜 接下来几天")
        shown = {}
        for t in upcoming:
            shown.setdefault(t["planned_date"], []).append(t)
        for ds in list(shown.keys())[:5]:
            items = shown[ds]
            st.markdown(f"- **{ds}**：{'、'.join(t['title'] for t in items)}")
    if summary["overdue_tasks"]:
        st.warning(f"有 {len(summary['overdue_tasks'])} 项逾期未完成，请及时调整。")

    st.divider()
    st.subheader("📋 全部任务（按日期）")
    _render_tasks_grouped(tasks, course_id, plan, interactive=True)

    _render_versions(plan, course_id)


def _render_create(course) -> None:
    st.header("创建复习计划")
    st.caption("计划将绑定当前课程；考试日期与每日时长已按课程信息预填，可修改。")
    if st.button("← 返回计划列表"):
        _set_view("list")
        st.rerun()
    if not course.get("exam_date_confirmed"):
        st.info("当前课程尚未确认实际考试日期，请在下方确认后创建计划。")

    with st.form("create_review_plan_form"):
        name = st.text_input("计划名称 *", placeholder="例如：期末冲刺计划")
        c1, c2 = st.columns(2)
        exam_date = c1.date_input("考试日期 *", value=_course_exam_date_default(course))
        daily = c2.number_input(
            "每天预计复习时长（分钟）*", min_value=30, max_value=1440, step=30,
            value=_daily_minutes_default(course),
        )
        c1, c2 = st.columns(2)
        daily_limit = c1.number_input(
            "每天任务数量上限（0=不限）", min_value=0, max_value=20, step=1, value=0,
        )
        weekly = c2.slider("每周复习天数（其余为休息日）", min_value=1, max_value=7, value=7)
        study_on_exam = st.checkbox("考试当天也安排复习任务", value=False)
        prefs = st.multiselect("复习偏好（可多选）", options=PREFERENCE_OPTIONS)
        custom = st.text_input("其他自定义要求（可选）")
        submitted = st.form_submit_button("创建计划", type="primary", use_container_width=True)

    if submitted:
        errors = []
        if not name or not name.strip():
            errors.append("请填写计划名称。")
        err = validate_exam_date(exam_date)
        if not err and exam_date <= date.today():
            err = "考试日期必须晚于今天（剩余备考天数不足）。"
        if err:
            errors.append(err)
        if errors:
            for e in errors:
                st.error(e)
            return
        preferences = list(prefs or [])
        if custom and custom.strip():
            preferences.append(f"自定义：{custom.strip()}")
        try:
            plan = rps.create_plan(
                course["id"], name.strip(), date.today().isoformat(), exam_date.isoformat(),
                int(daily), int(daily_limit), int(weekly), bool(study_on_exam), preferences,
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"创建计划失败：{exc}")
            return
        st.session_state[_SELECTED_KEY] = plan["id"]
        st.session_state.pop(_PREVIEW_KEY, None)
        st.session_state["review_plan_flash"] = f"计划「{plan['name']}」已创建，接下来可生成或手动添加任务。"
        _set_view("plan")
        st.rerun()


def _render_list(course) -> None:
    st.header("复习计划")
    st.caption(f"当前课程：{course['name']}。所有计划严格绑定该课程，与其他课程隔离。")

    b1, _ = st.columns([1, 3])
    if b1.button("➕ 创建复习计划", type="primary"):
        _set_view("create")
        st.rerun()

    plans = rps.list_plans(course["id"])
    if not plans:
        st.write("")
        st.info("当前课程还没有复习计划。点击「创建复习计划」开始，先填写计划设置，再生成或手动添加任务。")
        return

    st.write(f"共 **{len(plans)}** 个计划")
    for plan in plans:
        with st.container(border=True):
            st.markdown(f"**{plan['name']}**")
            st.caption(f"状态：{_status_label(plan['status'])} · 考试日期：{plan['exam_date']}")
            total = int(plan.get("total_tasks") or 0)
            done = int(plan.get("completed_tasks") or 0)
            st.progress((done / total) if total else 0.0)
            st.caption(f"任务 {done}/{total} · 每天 {plan['daily_minutes']} 分钟")
            c1, c2 = st.columns(2)
            if c1.button("查看/执行", key=f"open_plan_{plan['id']}", type="primary"):
                st.session_state[_SELECTED_KEY] = plan["id"]
                st.session_state.pop(_PREVIEW_KEY, None)
                _set_view("plan")
                st.rerun()
            if c2.button("删除", key=f"del_plan_btn_{plan['id']}"):
                _delete_plan_dialog(plan["id"], course["id"], plan["name"])


def render() -> None:
    course = navbar.get_current_course()
    if course is None:
        placeholder.render_no_course("复习计划")
        return

    _flash()

    view = _view()
    if view == "create":
        _render_create(course)
        return

    selected_id = st.session_state.get(_SELECTED_KEY)
    plan = rps.get_plan(selected_id, course["id"]) if selected_id else None
    if view == "plan" and plan is not None:
        _render_plan(plan, course["id"])
        return

    _render_list(course)
