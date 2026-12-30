# -*- coding: utf-8 -*-
"""
考前速记页面（第五模块，原「考前速记」占位替换为完整页面）。

产品定位：考前最后 30 分钟冲刺记忆，不是完整课程总结。系统主动筛选最重要、
最值得记、最可能在考试中派上用场的内容，内容多少服从记忆时间。

- 未选择课程时显示空状态；
- 顶部「考前 30 分钟冲刺」倒计时式节奏 + 四阶段完成状态 + 进度条；
- 四阶段：核心概念 / 必记公式 / 易错点与解题套路 / 快速自测；
- 支持按章节 / 重要程度 / 搜索筛选知识点；概念/公式/易错点支持展开收起；
- 快速记忆卡片：翻面、上一张/下一张、标记已掌握/需要复习、按章节查看；
- 学习状态（掌握/需要复习）持久化，刷新/重进课程后保留；
- 生成策略：仅用户点击按钮生成一次并保存，后续直接读取，绝不打开页面就调 AI。
"""
import time

import streamlit as st

from services import api_settings_service, quick_memory_ai as qma, quick_memory_service as qms
from ui import navbar, placeholder
from utils import markdown_latex

_KEY_STARTED = "qm_started_at"
_KEY_CARD_INDEX = "qm_card_index"
_KEY_CARD_FLIPPED = "qm_card_flipped"


def _flash() -> None:
    for key, fn in (("qm_flash", st.success), ("qm_error", st.error)):
        val = st.session_state.pop(key, None)
        if val:
            fn(val)
    warns = st.session_state.pop("qm_warnings", None)
    if warns:
        with st.expander("⚠️ 提示", expanded=True):
            for w in warns:
                st.markdown(f"- {w}")


def _on_progress(course_id, item_type, item_id, status) -> None:
    try:
        qms.set_progress(course_id, item_type, item_id, status)
        st.session_state["qm_flash"] = "学习状态已更新。"
    except Exception as exc:  # noqa: BLE001
        st.session_state["qm_error"] = f"更新学习状态失败：{exc}"


def _do_system(course_id) -> None:
    try:
        payload = qms.build_system_pack(course_id)
        existing = qms.get_pack_meta(course_id)
        if (
            existing
            and existing.get("source") == qms.SOURCE_SYSTEM
            and existing.get("data_signature") == payload["data_signature"]
        ):
            st.session_state["qm_flash"] = "课程资料未变化，已有系统速记无需重新生成。"
        else:
            qms.save_pack(course_id, payload)
            st.session_state["qm_flash"] = "已根据课程资料生成系统速记（高频考点 + 回忆自测，本地免费）。"
    except Exception as exc:  # noqa: BLE001
        st.session_state["qm_error"] = f"生成失败：{exc}"


def _do_sample(course_id) -> None:
    try:
        qms.save_pack(course_id, qma.build_sample_pack())
        st.session_state["qm_flash"] = "已生成示例速记（演示内容，非本课程真实资料）。"
    except Exception as exc:  # noqa: BLE001
        st.session_state["qm_error"] = f"生成失败：{exc}"


def _do_ai(course_id) -> None:
    try:
        with st.spinner("AI 正在生成考前速记，可能需要 1～3 分钟，请勿重复点击。"):
            result = qma.generate_ai_and_save(course_id)
        st.session_state["qm_flash"] = "已生成 AI 考前速记并保存（后续直接读取，不重复调用）。"
        if result.get("warnings"):
            st.session_state["qm_warnings"] = result["warnings"]
    except Exception as exc:  # noqa: BLE001
        st.session_state["qm_error"] = f"AI 生成失败：{exc}"


# ---- 倒计时式节奏 ----
def _render_countdown() -> None:
    started = st.session_state.get(_KEY_STARTED)
    if started is None:
        st.caption("⏱️ 30 分钟冲刺节奏仅作浏览建议，不强制等待计时结束。")
        if st.button("⏱️ 开始计时", key="qm_start_btn"):
            st.session_state[_KEY_STARTED] = time.time()
            st.rerun()
    else:
        elapsed = int(time.time() - started)
        remain = max(0, 30 * 60 - elapsed)
        mm, ss = divmod(remain, 60)
        st.markdown(f"**⏱️ 已用时 {elapsed // 60:02d}:{elapsed % 60:02d} · 剩余约 {mm:02d}:{ss:02d}**")
        if remain == 0:
            st.warning("已超过建议的 30 分钟，请尽快完成最后自测。")
        if st.button("🔁 重新计时", key="qm_reset_btn"):
            st.session_state[_KEY_STARTED] = time.time()
            st.rerun()

    cols = st.columns(4)
    done = 0
    for i, (key, label) in enumerate(qms.PHASES):
        if cols[i].checkbox(label, key=f"qm_phase_done_{key}"):
            done += 1
    st.progress(done / 4, text=f"阶段完成 {done}/4")


# ---- 筛选 ----
def _render_filters(course_id):
    chapters = qms.list_chapters(course_id)
    c1, c2, c3 = st.columns([1, 1, 2])
    chapter = c1.selectbox("章节", ["全部章节"] + chapters, key="qm_filter_chapter")
    importance = c2.multiselect(
        "重要程度",
        list(qms.IMPORTANCE_LABELS.values()),
        default=list(qms.IMPORTANCE_LABELS.values()),
        key="qm_filter_importance",
    )
    search = c3.text_input(
        "搜索知识点", key="qm_filter_search", placeholder="输入关键词，如：条件概率"
    )
    return chapter, importance, search


def _apply_filters(items, chapter, importance_labels, search):
    want_imp = {k for k, v in qms.IMPORTANCE_LABELS.items() if v in importance_labels}
    if chapter and chapter != "全部章节":
        items = [it for it in items if it.get("chapter") == chapter]
    if importance_labels and want_imp:
        items = [it for it in items if it.get("importance") in want_imp]
    if search and search.strip():
        s = search.strip().lower()
        items = [
            it
            for it in items
            if s in (it.get("name") or "").lower()
            or s in (it.get("search_text") or "").lower()
        ]
    return items


# ---- 条目渲染 ----
def _progress_controls(item_type, item_id, course_id, progress) -> None:
    status = progress.get((item_type, item_id))
    c1, c2, c3 = st.columns([1, 1, 2])
    c1.button(
        "✓ 已掌握",
        key=f"qm_m_{item_type}_{item_id}",
        on_click=_on_progress,
        args=(course_id, item_type, item_id, qms.STATUS_MASTERED),
        disabled=(status == qms.STATUS_MASTERED),
    )
    c2.button(
        "🔁 需要复习",
        key=f"qm_r_{item_type}_{item_id}",
        on_click=_on_progress,
        args=(course_id, item_type, item_id, qms.STATUS_REVIEW),
        disabled=(status == qms.STATUS_REVIEW),
    )
    c3.caption(f"状态：{qms.STATUS_LABELS.get(status, '未标记')}")


def _render_concept(it, course_id, progress) -> None:
    with st.expander(it["name"], expanded=False):
        st.markdown(
            f"**重要程度**：{qms.IMPORTANCE_LABELS[it['importance']]}"
            + (f" · {it['importance_basis']}" if it.get("importance_basis") else "")
        )
        if it.get("summary"):
            st.markdown(f"**一句话**：{it['summary']}")
        c = it.get("content") or {}
        if c.get("definition"):
            markdown_latex.render_markdown(f"**核心定义**：{c['definition']}")
        else:
            st.caption("核心定义：待补充（系统未从题库可靠提取，请结合教材/笔记，或使用「AI 生成」）。")
        if c.get("explanation"):
            markdown_latex.render_markdown(f"**简明解释**：{c['explanation']}")
        key_points = c.get("key_points") or []
        if key_points:
            st.markdown("**关键结论**：" + "；".join(key_points))
        if c.get("evidence"):
            st.caption(f"关联真题：{c['evidence']}")
        _progress_controls("item", it["id"], course_id, progress)


def _render_formula(it, course_id, progress) -> None:
    with st.expander(it["name"], expanded=False):
        c = it.get("content") or {}
        if c.get("latex"):
            markdown_latex.render_markdown(f"$${c['latex']}$$")
        if it.get("summary"):
            st.markdown(f"**含义**：{it['summary']}")
        if c.get("symbols"):
            markdown_latex.render_markdown(f"**符号解释**：{c['symbols']}")
        if c.get("condition"):
            st.markdown(f"**使用条件**：{c['condition']}")
        if c.get("scenario"):
            st.markdown(f"**适用场景**：{c['scenario']}")
        if c.get("pitfall"):
            st.markdown(f"**容易出错**：{c['pitfall']}")
        _progress_controls("item", it["id"], course_id, progress)


def _render_pitfall(it, course_id, progress) -> None:
    with st.expander(it["name"], expanded=False):
        c = it.get("content") or {}
        if c.get("category"):
            st.markdown(f"**类型**：{c['category']}")
        if c.get("mistake"):
            markdown_latex.render_markdown(f"**错误表现**：{c['mistake']}")
        if c.get("correction"):
            markdown_latex.render_markdown(f"**正确记忆方法**：{c['correction']}")
        _progress_controls("item", it["id"], course_id, progress)


def _render_item_list(items, course_id, progress, kind) -> None:
    st.markdown(f"共 **{len(items)}** 条")
    if not items:
        if kind == qms.KIND_FORMULA:
            st.info("本节暂无公式。系统无法从 OCR 可靠提取公式，可切换到「示例速记」或使用「AI 生成」。")
        elif kind == qms.KIND_PITFALL:
            st.info("本节暂无易错点。系统无法从题库可靠提取易错点，可切换到「示例速记」或使用「AI 生成」。")
        else:
            st.info("本节暂无内容。请先到「PDF 解析」识别并确认知识点，或使用「示例速记 / AI 生成」。")
        return
    for it in items:
        if it["kind"] == qms.KIND_FORMULA:
            _render_formula(it, course_id, progress)
        elif it["kind"] == qms.KIND_PITFALL:
            _render_pitfall(it, course_id, progress)
        else:
            _render_concept(it, course_id, progress)


def _render_quiz(course_id, progress) -> None:
    quiz = qms.list_quiz(course_id)
    st.markdown(f"共 **{len(quiz)}** 道")
    if not quiz:
        st.info("本节暂无快速自测题。")
        return
    for i, q in enumerate(quiz):
        with st.expander(f"{i + 1}. [{q['qtype']}] {q['question']}", expanded=False):
            st.markdown(f"**答案**：{q.get('answer') or '（无）'}")
            if q.get("explanation"):
                st.markdown(f"**解释**：{q['explanation']}")
            _progress_controls("quiz", q["id"], course_id, progress)


# ---- 快速记忆卡片 ----
def _render_cards(course_id, progress) -> None:
    st.subheader("🎴 快速记忆卡片")
    chapters = qms.list_chapters(course_id)
    chapter = st.selectbox(
        "按章节查看卡片", ["全部章节"] + chapters, key="qm_card_chapter_sel"
    )
    cards = qms.list_cards(course_id, chapter=None if chapter == "全部章节" else chapter)
    if not cards:
        st.info("暂无记忆卡片（可切换到「示例速记」或使用「AI 生成」获取）。")
        return

    idx = st.session_state.get(_KEY_CARD_INDEX, 0)
    if idx < 0 or idx >= len(cards):
        idx = 0
    st.session_state[_KEY_CARD_INDEX] = idx
    card = cards[idx]
    flipped = bool(st.session_state.get(_KEY_CARD_FLIPPED, False))

    with st.container(border=True):
        st.caption(f"卡片 {idx + 1} / {len(cards)}")
        if card.get("chapter"):
            st.caption(f"章节：{card['chapter']}")
        if not flipped:
            markdown_latex.render_markdown(f"**正面**：{card['front']}")
        else:
            markdown_latex.render_markdown(f"**背面**：{card['back']}")

    b1, b2, b3, b4, b5 = st.columns(5)
    if b1.button("⬅ 上一张", key="qm_card_prev", disabled=(idx == 0)):
        st.session_state[_KEY_CARD_INDEX] = idx - 1
        st.session_state[_KEY_CARD_FLIPPED] = False
        st.rerun()
    if b2.button("➡ 下一张", key="qm_card_next", disabled=(idx >= len(cards) - 1)):
        st.session_state[_KEY_CARD_INDEX] = idx + 1
        st.session_state[_KEY_CARD_FLIPPED] = False
        st.rerun()
    if b3.button("🔄 显示答案" if not flipped else "🙈 隐藏答案", key="qm_card_flip"):
        st.session_state[_KEY_CARD_FLIPPED] = not flipped
        st.rerun()
    status = progress.get(("card", card["id"]))
    b4.button(
        "✓ 掌握",
        key=f"qm_card_m_{card['id']}",
        on_click=_on_progress,
        args=(course_id, "card", card["id"], qms.STATUS_MASTERED),
        disabled=(status == qms.STATUS_MASTERED),
    )
    b5.button(
        "🔁 复习",
        key=f"qm_card_r_{card['id']}",
        on_click=_on_progress,
        args=(course_id, "card", card["id"], qms.STATUS_REVIEW),
        disabled=(status == qms.STATUS_REVIEW),
    )
    st.caption(f"当前卡片状态：{qms.STATUS_LABELS.get(status, '未标记')}")


# ---- 生成与管理 ----
def _render_empty(course) -> None:
    course_id = course["id"]
    st.info(
        "本课程还没有生成考前速记。系统**不会**在打开页面时自动调用 AI，"
        "请选择一种方式生成（生成后保存，后续直接读取）："
    )
    c1, c2, c3 = st.columns(3)
    with c1:
        st.markdown("**📊 从课程资料生成**")
        st.caption("基于本课程已确认的知识点与题目考频，自动筛选高频考点（本地、免费、不调用 AI）。")
        if st.button("📊 生成系统速记", key="qm_gen_system"):
            _do_system(course_id)
            st.rerun()
    with c2:
        st.markdown("**🧪 生成示例速记**")
        st.caption("内置概率论示例，用于快速体验功能（非本课程真实资料）。")
        if st.button("🧪 生成示例速记", key="qm_gen_sample"):
            _do_sample(course_id)
            st.rerun()
    with c3:
        configured = api_settings_service.is_configured()
        st.markdown("**🤖 AI 生成**")
        st.caption("基于课程资料由 AI 生成，需已配置 API（仅在点击时调用一次）。")
        if st.button("🤖 AI 生成", key="qm_gen_ai", disabled=not configured):
            _do_ai(course_id)
            st.rerun()
        if not configured:
            st.caption("未配置 API，此按钮不可用。")


def _render_source_badge(pack) -> None:
    source = pack.get("source")
    label = qms.SOURCE_LABELS.get(source, source)
    if source == qms.SOURCE_SAMPLE:
        st.warning(f"{label}：以下为内置示例（概率论第三章），并非本课程真实资料，仅用于演示。")
    else:
        st.info(f"内容来源：{label}")
    note = pack.get("content_note")
    if note:
        st.caption(note)


def _render_phases(course_id, pack) -> None:
    all_items = qms.list_items(course_id)
    chapter, importance_labels, search = _render_filters(course_id)
    progress = qms.get_progress_map(course_id)

    concept_items = _apply_filters(
        [i for i in all_items if i["kind"] == qms.KIND_CONCEPT],
        chapter, importance_labels, search,
    )
    formula_items = _apply_filters(
        [i for i in all_items if i["kind"] == qms.KIND_FORMULA],
        chapter, importance_labels, search,
    )
    pitfall_items = _apply_filters(
        [i for i in all_items if i["kind"] == qms.KIND_PITFALL],
        chapter, importance_labels, search,
    )

    tabs = st.tabs([label for _, label in qms.PHASES])
    with tabs[0]:
        _render_item_list(concept_items, course_id, progress, qms.KIND_CONCEPT)
    with tabs[1]:
        _render_item_list(formula_items, course_id, progress, qms.KIND_FORMULA)
    with tabs[2]:
        _render_item_list(pitfall_items, course_id, progress, qms.KIND_PITFALL)
    with tabs[3]:
        _render_quiz(course_id, progress)


def _render_manage(course, pack) -> None:
    st.subheader("📦 速记资料管理")
    st.caption(
        f"内容来源：{qms.SOURCE_LABELS.get(pack.get('source'), pack.get('source'))} · "
        f"上次生成/更新：{pack.get('updated_at') or '—'}"
    )
    with st.expander("重新生成 / 清空"):
        st.caption("重新生成会用新内容替换当前速记；学习状态按条目记录，替换后可能需重新标记。")
        c1, c2, c3, c4 = st.columns(4)
        if c1.button("📊 系统速记", key="qm_regen_system"):
            _do_system(course["id"])
            st.rerun()
        if c2.button("🧪 示例速记", key="qm_regen_sample"):
            _do_sample(course["id"])
            st.rerun()
        configured = api_settings_service.is_configured()
        if c3.button("🤖 AI 生成", key="qm_regen_ai", disabled=not configured):
            _do_ai(course["id"])
            st.rerun()
        if c4.button("🗑 清空速记", key="qm_clear"):
            qms.delete_pack(course["id"])
            st.session_state["qm_flash"] = "已清空本课程速记内容。"
            st.rerun()


def render() -> None:
    course = navbar.get_current_course()
    if course is None:
        placeholder.render_no_course("考前速记")
        return

    _flash()
    course_id = course["id"]
    st.header("考前速记")
    st.subheader("⚡ 考前 30 分钟冲刺")
    remaining = course.get("remaining_days")
    days_text = f"距考试 {remaining} 天" if remaining is not None else "距考试天数待确认"
    st.caption(f"当前课程：{course['name']} · {days_text} · 目标：考前最后 30 分钟尽可能少丢分")

    _render_countdown()

    pack = qms.get_pack_meta(course_id)
    if pack is None:
        _render_empty(course)
        return

    _render_source_badge(pack)
    _render_phases(course_id, pack)
    st.divider()
    _render_cards(course_id, qms.get_progress_map(course_id))
    st.divider()
    _render_manage(course, pack)
