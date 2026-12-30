# -*- coding: utf-8 -*-
"""
题目拆分面板
在 PDF 解析页面内提供：拆分、查看题目列表、查看原题图片与 OCR 文字、
查看待复核题目、手动修改题号/题型/题干/分值、重新拆分、一键清空待复核题目内容。
"""
import os

import streamlit as st

from services import (
    ai_service,
    knowledge_service,
    paper_service,
    pdf_service,
    question_service,
)

_STATUS_LABELS = {
    "draft": "已拆分",
    "needs_review": "待复核",
    "confirmed": "已确认",
}


def _status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status or "未知")


def _q_label(q) -> str:
    no = q["question_no"] or "无题号"
    return f"{no} · {q['question_type'] or '未知'} · 第{q['page_start']}-{q['page_end']}页"


def _render_question_detail(q) -> None:
    conf = q.get("confidence")
    conf_text = f"{float(conf):.2f}" if conf is not None else "-"
    st.caption(
        f"题号：{q['question_no'] or '（无）'} · 题型：{q['question_type'] or '未知'} · "
        f"分值：{q['score'] or '（未识别）'} · 页码：{q['page_start']}–{q['page_end']} · "
        f"置信度：{conf_text} · 状态：{_status_label(q['status'])}"
    )

    regions = question_service.get_question_regions(q)
    if regions:
        cols = st.columns(min(len(regions), 3))
        for i, reg in enumerate(regions):
            crop_rel = reg.get("crop")
            crop_abs = question_service.get_crop_path(crop_rel) if crop_rel else None
            with cols[i % len(cols)]:
                if crop_abs and os.path.isfile(crop_abs):
                    st.image(crop_abs, caption=f"第 {reg['page_no']} 页原题区域")
                else:
                    st.caption(f"第 {reg['page_no']} 页原题区域图片缺失")

    st.markdown("**题干（OCR 文字，仅作辅助）**")
    st.text(q["stem"] or "（无题干）")

    options = question_service.get_question_options(q)
    if options:
        st.markdown("**选项**")
        st.text("\n".join(options))


def _render_knowledge_points(q, editable=False) -> None:
    """查看/管理当前题目的知识点（只展示这一题，不一次性堆出整卷知识点）。"""
    st.markdown("**知识点**")
    st.caption(
        "AI 识别的知识点默认为「待人工确认」；人工新增/修改的知识点标记为人工并受保护，"
        "AI 后续识别不会覆盖。"
    )
    kps = question_service.get_knowledge_points(q["id"])
    if not kps:
        st.caption("暂无知识点。")
    for kp in kps:
        source_label = "人工" if kp["source"] == "manual" else "AI"
        verified_label = "已人工确认" if kp["verified"] else "待人工确认"
        importance_label = "主要" if kp["importance"] == "primary" else "次要"
        conf_text = (
            f"{kp['confidence']:.2f}" if kp.get("confidence") is not None else "—"
        )
        low_conf = (
            not kp["verified"]
            and kp.get("confidence") is not None
            and kp["confidence"] < knowledge_service.LOW_CONFIDENCE_THRESHOLD
        )
        low_text = " · ⚠️ 低置信度" if low_conf else ""
        st.markdown(
            f"- **{kp['knowledge_point']}** · {importance_label} · 来源：{source_label} · "
            f"{verified_label} · 置信度：{conf_text}{low_text}"
        )
        if not editable:
            continue

        if kp["source"] == "ai" and not kp["verified"]:
            if st.button(
                "确认该 AI 知识点",
                key=f"kp_confirm_{kp['id']}",
                use_container_width=False,
            ):
                question_service.confirm_knowledge_point(kp["id"])
                st.session_state["question_flash"] = "已人工确认该 AI 知识点。"
                st.rerun()

        with st.expander(f"编辑 / 删除：{kp['knowledge_point']}（#{kp['id']}）", expanded=False):
            with st.form(f"kp_edit_{kp['id']}"):
                new_name = st.text_input(
                    "知识点名称",
                    value=kp["knowledge_point"],
                    key=f"kp_edit_name_{kp['id']}",
                )
                imp_index = 0 if kp["importance"] == "primary" else 1
                new_imp_label = st.selectbox(
                    "重要程度",
                    ["主要", "次要"],
                    index=imp_index,
                    key=f"kp_edit_imp_{kp['id']}",
                )
                save_kp = st.form_submit_button(
                    "保存修改（转为人工知识点）", use_container_width=True
                )
            if save_kp:
                try:
                    question_service.update_knowledge_point(
                        kp["id"],
                        new_name,
                        "primary" if new_imp_label == "主要" else "secondary",
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["question_flash"] = (
                        f"已更新知识点：{new_name.strip()}（人工来源，已确认）。"
                    )
                    st.rerun()
            if st.button(
                "删除该知识点", key=f"kp_delete_{kp['id']}", use_container_width=False
            ):
                question_service.delete_knowledge_point(kp["id"])
                st.session_state["question_flash"] = "已删除该知识点。"
                st.rerun()

    if editable:
        with st.form(f"kp_add_{q['id']}"):
            c1, c2 = st.columns([3, 1])
            new_kp = c1.text_input(
                "新增人工知识点", key=f"kp_add_name_{q['id']}"
            )
            add_imp_label = c2.selectbox(
                "重要程度", ["主要", "次要"], index=1, key=f"kp_add_imp_{q['id']}"
            )
            add_kp = st.form_submit_button("添加人工知识点", use_container_width=True)
        if add_kp:
            try:
                kp = question_service.add_manual_knowledge_point(
                    q["id"],
                    new_kp,
                    "primary" if add_imp_label == "主要" else "secondary",
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["question_flash"] = (
                    f"已添加人工知识点：{kp['knowledge_point']}。"
                )
                st.rerun()


def _render_paper_assignment(q) -> None:
    """手动设置当前题目的试卷归属（可设为未归属）。"""
    st.markdown("**试卷归属**")
    papers = paper_service.list_papers(q["pdf_id"])
    if not papers:
        st.caption(
            "当前 PDF 还没有试卷，请先在「📑 试卷与年份管理」中创建试卷并设置页码范围。"
        )
        return
    paper_map = {p["id"]: p for p in papers}
    # 用 0 作为「未归属」的界面选项值，保存时转换为数据库的 NULL。
    options = [0] + [p["id"] for p in papers]
    current_id = q.get("paper_id")
    if current_id not in paper_map:
        current_id = 0
    selected = st.selectbox(
        "试卷归属",
        options=options,
        index=options.index(current_id),
        format_func=lambda pid: (
            "未归属"
            if pid == 0
            else f"{paper_map[pid]['name']}（{paper_map[pid]['year'] or '年份未填写'}，"
            f"{paper_map[pid]['page_start']}-{paper_map[pid]['page_end']} 页）"
        ),
        key=f"q_paper_select_{q['id']}",
    )
    selected_paper_id = None if selected == 0 else selected
    if st.button(
        "保存试卷归属", key=f"q_paper_save_{q['id']}", use_container_width=True
    ):
        try:
            paper_service.assign_question_paper(q["id"], selected_paper_id)
        except Exception as exc:  # noqa: BLE001
            st.error(f"设置试卷归属失败：{exc}")
        else:
            st.session_state["question_flash"] = (
                "已更新该题的试卷归属。"
                if selected_paper_id is not None
                else "已将该题设为未归属试卷。"
            )
            st.rerun()


def _run_knowledge_batch(pdf_id, include_images=False, force=False) -> None:
    """批量识别知识点并显示逐题进度与结果统计。"""
    progress = st.progress(0, text="准备识别知识点...")

    def _on_progress(info: dict) -> None:
        total = max(int(info.get("total") or 0), 1)
        current = int(info.get("current") or 0)
        status_label = {"success": "成功", "failed": "失败", "skipped": "跳过"}.get(
            info.get("status"), ""
        )
        progress.progress(
            min(current / total, 1.0),
            text=(
                f"知识点识别 {current}/{total} · 题号 "
                f"{info.get('question_no') or '—'} · {status_label}"
            ),
        )

    try:
        with st.spinner("正在逐题识别知识点（仅处理已确认且有效的题目）..."):
            summary = knowledge_service.identify_pdf_knowledge_points(
                pdf_id,
                force=force,
                include_images=include_images,
                progress_callback=_on_progress,
            )
    except ai_service.AIServiceError as exc:
        st.error(f"无法识别知识点：{exc}")
        return
    except Exception as exc:  # noqa: BLE001
        st.error(f"知识点识别失败：{exc}")
        return

    if summary["eligible"] == 0:
        st.info("没有可识别的题目：只有已确认且内容有效的题目才会发送给 AI。")
        return
    if summary["success"] == 0 and summary["failed"] == 0:
        st.session_state["question_flash"] = (
            f"知识点识别已完成：{summary['skipped']} 道题已有最新 AI 结果，"
            "已跳过以节省 API 费用。"
        )
        st.rerun()

    st.session_state["question_flash"] = (
        f"知识点识别完成：可识别 {summary['eligible']} 道；成功 {summary['success']} 道，"
        f"失败 {summary['failed']} 道，跳过 {summary['skipped']} 道（已有最新结果），"
        f"另有 {summary['excluded']} 道未纳入（draft/待复核/已清空/空题干）。"
        f"本次新保存 AI 知识点 {summary['knowledge_point_count']} 个。"
    )
    if summary["errors"]:
        details = "；".join(
            f"题 {e['question_no'] or e['question_id']}：{e['error']}"
            for e in summary["errors"][:3]
        )
        if len(summary["errors"]) > 3:
            details += f"；另有 {len(summary['errors']) - 3} 道失败"
        st.session_state["question_error"] = (
            f"部分题目知识点识别失败（已有知识点保持不变）：{details}"
        )
    st.rerun()


def _run_split(pdf_id, allow_replace_confirmed=False) -> None:
    try:
        with st.spinner("正在拆分题目（本地规则，不调用 AI）..."):
            summary = question_service.split_pdf(
                pdf_id, allow_replace_confirmed=allow_replace_confirmed
            )
    except question_service.SplitConfirmationRequired as exc:
        st.session_state["question_error"] = str(exc)
        st.rerun()
    except Exception as exc:  # noqa: BLE001
        st.session_state["question_error"] = f"拆分失败，已保留原题目：{exc}"
        st.rerun()

    if summary.get("replaced_count"):
        st.session_state["question_flash"] = (
            f"拆分完成：共 {summary['count']} 道题，其中 {summary['needs_review']} 道待复核；"
            f"已用本次新题替换旧题 {summary['replaced_count']} 道"
            f"（其中已确认 {summary['replaced_confirmed']} 道，关联知识点 "
            f"{summary.get('replaced_knowledge_points', 0)} 条）。"
            f"替换记录 #{summary.get('run_id')}，旧题快照与裁剪图已保留，"
            "原始 PDF、页面图片和逐行 OCR 数据未改动。"
        )
    else:
        st.session_state["question_flash"] = (
            f"拆分完成：共 {summary['count']} 道题，其中 {summary['needs_review']} 道待复核。"
        )
    st.rerun()


@st.dialog("确认重新拆分全部题目")
def _confirm_resplit(pdf_id, total_count, confirmed_count):
    st.warning(
        f"当前试卷共有 {total_count} 道旧题，其中 {confirmed_count} 道已确认。"
        "重新拆分将按当前 OCR 重新生成整套题目，并在成功后整体替换该 PDF 的全部旧题，"
        "包括已确认题目、人工修改内容、关联知识点以及题目原有的试卷归属。"
        "系统无法可靠判断新旧题目的一一对应关系；旧题裁剪图和替换快照会保留用于恢复，"
        "原始 PDF、页面图片和逐行 OCR 数据不会被删除，也不影响其他 PDF 或课程。"
        "如希望保留已确认题目，请点击取消并人工处理。"
    )
    c1, c2 = st.columns(2)
    if c1.button(
        "取消（保留旧题）", key=f"resplit_cancel_{pdf_id}", use_container_width=True
    ):
        st.rerun()
    if c2.button(
        "确认替换全部题目",
        key=f"resplit_confirm_{pdf_id}",
        type="primary",
        use_container_width=True,
    ):
        _run_split(pdf_id, allow_replace_confirmed=True)


@st.dialog("确认清空待复核题目内容")
def _confirm_clear_review(pdf_id, course_id, count):
    st.warning(
        f"将清空当前试卷中 {count} 道待复核题目的题干、选项和分值，"
        "并将这些题目改为「已确认」。题号、题型和题目记录会保留，"
        "已确认的题目不受影响，操作不可撤销。"
    )
    if st.button("确认清空", type="primary", key=f"confirm_clear_review_{pdf_id}"):
        result = question_service.clear_review_questions(pdf_id=pdf_id, course_id=course_id)
        st.session_state["question_flash"] = (
            f"已清空 {result['cleared']} 道待复核题目的内容，并标记为已确认。"
        )
        st.rerun()


def render(pdf: dict) -> None:
    pdf_id = pdf["id"]

    flash = st.session_state.pop("question_flash", None)
    if flash:
        st.success(flash)
    error = st.session_state.pop("question_error", None)
    if error:
        st.error(error)

    pages = pdf_service.list_pages(pdf_id)
    has_ocr = any(p["ocr_status"] in ("done", "review") for p in pages)
    if not has_ocr:
        st.info("请先在上方「开始识别」完成 OCR，再进行题目拆分。")
        return

    questions = question_service.list_questions(pdf_id)

    if questions:
        needs = sum(1 for q in questions if q["needs_review"] or q["status"] == "needs_review")
        confirmed = sum(1 for q in questions if q["status"] == "confirmed")
        c1, c2, c3 = st.columns(3)
        c1.metric("题目总数", len(questions))
        c2.metric("待复核", needs)
        c3.metric("已确认", confirmed)
        c1, c2 = st.columns(2)
        if c1.button("重新拆分全部题目", key=f"question_resplit_{pdf_id}", use_container_width=True):
            if confirmed > 0:
                _confirm_resplit(pdf_id, len(questions), confirmed)
            else:
                _run_split(pdf_id)
        if needs > 0:
            if c2.button(
                "一键清空待复核题目内容",
                key=f"question_clear_review_{pdf_id}",
                use_container_width=True,
            ):
                _confirm_clear_review(pdf_id, pdf["course_id"], needs)

        analyzable_count = sum(
            1 for q in questions if question_service.is_question_analyzable(q)
        )
        kp_stats = question_service.get_knowledge_point_stats(
            pdf_id, knowledge_service.LOW_CONFIDENCE_THRESHOLD
        )
        with st.container(border=True):
            st.markdown("**🧠 AI 知识点识别**")
            st.caption(
                f"仅处理已确认且内容有效的题目：当前可识别 {analyzable_count} 道；"
                "draft、待复核、已清空或空题干题目不会发送给 AI。"
                "每道题单独请求，默认跳过内容未变化且已有最新结果的题目。"
            )
            st.caption(
                f"当前已保存知识点 {kp_stats['total']} 条：待人工确认 {kp_stats['pending']} 条，"
                f"其中低置信度 {kp_stats['low_confidence']} 条；逐题查看与修改见下方题目详情。"
            )
            o1, o2 = st.columns(2)
            include_images = o1.checkbox(
                "附带题目裁剪图（需模型支持视觉，可能增加费用）",
                value=False,
                key=f"kp_include_images_{pdf_id}",
            )
            force = o2.checkbox(
                "重新识别内容未变化的题目（默认跳过以节省 API 费用）",
                value=False,
                key=f"kp_force_{pdf_id}",
            )
            if st.button(
                "批量识别知识点",
                key=f"kp_batch_{pdf_id}",
                type="primary",
                use_container_width=True,
            ):
                _run_knowledge_batch(
                    pdf_id, include_images=include_images, force=force
                )
    else:
        st.caption("该试卷还没有拆分结果。")
        if st.button("开始拆分题目", type="primary", key=f"question_split_{pdf_id}"):
            _run_split(pdf_id)

    if not questions:
        return

    qmap = {q["id"]: q for q in questions}

    # 用单选切换视图（不再嵌套 st.tabs，避免外层导航栏被重复渲染）
    view_mode = st.radio(
        "题目拆分视图",
        ["查看 / 编辑", "待复核"],
        horizontal=True,
        key=f"question_view_mode_{pdf_id}",
    )

    if view_mode == "查看 / 编辑":
        rows = [
            {
                "题号": q["question_no"] or "—",
                "题型": q["question_type"] or "未知",
                "分值": q["score"] or "",
                "页码": f"{q['page_start']}-{q['page_end']}",
                "状态": _status_label(q["status"]),
            }
            for q in questions
        ]
        st.dataframe(rows, use_container_width=True)

        selected_qid = st.selectbox(
            "选择题目查看 / 编辑",
            options=list(qmap.keys()),
            format_func=lambda i: _q_label(qmap[i]),
            key=f"question_select_{pdf_id}",
        )
        q = qmap[selected_qid]

        st.divider()
        _render_question_detail(q)
        _render_paper_assignment(q)

        with st.form(f"question_edit_{selected_qid}"):
            new_no = st.text_input("题号", value=q["question_no"] or "")
            # 题型：常见题型下拉 + 允许自定义扩展
            type_options = question_service.QUESTION_TYPES + ["（自定义…）"]
            if q["question_type"] in question_service.QUESTION_TYPES:
                type_index = question_service.QUESTION_TYPES.index(q["question_type"])
            else:
                type_index = len(question_service.QUESTION_TYPES)
            type_choice = st.selectbox("题型", type_options, index=type_index)
            if type_choice == "（自定义…）":
                custom_default = (
                    "" if q["question_type"] in question_service.QUESTION_TYPES else (q["question_type"] or "")
                )
                new_type = st.text_input("自定义题型", value=custom_default).strip() or "未知"
            else:
                new_type = type_choice
            new_stem = st.text_area("题干", value=q["stem"] or "", height=160)
            new_score = st.text_input("分值", value=q["score"] or "")
            c1, c2 = st.columns(2)
            save = c1.form_submit_button("保存修改（标记已确认）", type="primary", use_container_width=True)
            flag = c2.form_submit_button("标记待复核", use_container_width=True)

        if save:
            question_service.update_question(
                selected_qid,
                question_no=new_no,
                question_type=new_type,
                stem=new_stem,
                score=new_score,
                status="confirmed",
            )
            st.session_state["question_flash"] = "已保存题目修改。"
            st.rerun()
        elif flag:
            question_service.update_question(selected_qid, status="needs_review")
            st.session_state["question_flash"] = "已将该题标记为待复核。"
            st.rerun()

        _render_knowledge_points(q, editable=True)
    else:
        review_qs = [q for q in questions if q["needs_review"] or q["status"] == "needs_review"]
        if not review_qs:
            st.success("当前没有待复核的题目。")
        else:
            st.caption(f"共 {len(review_qs)} 道题需要人工复核，可在「查看 / 编辑」中修改并确认。")
            for q in review_qs:
                with st.expander(_q_label(q), expanded=False):
                    _render_question_detail(q)
                    _render_knowledge_points(q, editable=False)
