# -*- coding: utf-8 -*-
"""
试卷与年份管理面板（嵌入 PDF 解析页）。

- 新建/编辑/删除空试卷；
- 列出某 PDF 下全部试卷及关联题目数量；
- 按页码范围预览待关联题目、处理冲突与重叠页码范围、事务化批量关联。
"""
import streamlit as st

from services import paper_service, question_service


_ASSIGN_STATUS_LABELS = {
    "unassigned": "未归属",
    "conflict": "已归属其他试卷",
    "same_paper": "已属于本试卷",
}


def _run_batch_assign(paper_id, question_ids, reassign_conflicts, confirm_overlap) -> None:
    try:
        result = paper_service.batch_assign_questions_to_paper(
            paper_id,
            question_ids,
            reassign_conflicts=reassign_conflicts,
            confirm_overlap=confirm_overlap,
        )
    except Exception as exc:  # noqa: BLE001
        st.session_state["paper_error"] = f"批量关联失败，题目归属未改变：{exc}"
        st.rerun()

    message = (
        f"批量关联完成：新关联 {result['assigned']} 道"
        f"（其中未归属 {result['assigned_unassigned']} 道、改属 {result['reassigned']} 道），"
        f"已属于本试卷 {result['already_in_paper']} 道。"
    )
    if result["skipped_conflicts"]:
        message += (
            f"另有 {result['skipped_conflicts']} 道题已归属其他试卷，已跳过且未覆盖。"
        )
    st.session_state["paper_flash"] = message
    st.rerun()


def render(pdf: dict, page_count: int) -> None:
    pdf_id = pdf["id"]
    course_id = pdf["course_id"]
    max_page = max(int(page_count or 1), 1)

    flash = st.session_state.pop("paper_flash", None)
    if flash:
        st.success(flash)
    error = st.session_state.pop("paper_error", None)
    if error:
        st.error(error)

    questions = question_service.list_questions(pdf_id)
    papers = paper_service.list_papers_with_overlap(pdf_id)
    unassigned_count = sum(1 for q in questions if q.get("paper_id") is None)
    if questions and unassigned_count > 0:
        if not papers and unassigned_count == len(questions):
            st.warning(
                f"当前 PDF 尚未完成试卷归属整理，请创建试卷并设置页码范围。"
                f"（{unassigned_count} 道题目尚未归属，系统不会自动关联）"
            )
        else:
            st.warning(
                f"当前 PDF 还有 {unassigned_count} 道题目未归属试卷。"
                "请创建试卷并设置页码范围，或手动设置题目归属。"
            )

    old_names = []
    for q in questions:
        name = (q.get("paper_name") or "").strip()
        if name and name not in old_names:
            old_names.append(name)
    if old_names:
        shown = "、".join(old_names[:5]) + (" 等" if len(old_names) > 5 else "")
        st.caption(
            f"旧题目试卷名称参考：{shown}（仅作创建时的参考提示，"
            "不会自动创建试卷或关联题目）"
        )

    st.markdown("**新建试卷**")
    with st.form(f"paper_create_{pdf_id}"):
        new_name = st.text_input(
            "试卷名称 *",
            key=f"paper_new_name_{pdf_id}",
            placeholder="例如：2024-2025 学年期末考试",
        )
        c1, c2, c3 = st.columns(3)
        new_year = c1.text_input(
            "年份（可选）",
            key=f"paper_new_year_{pdf_id}",
            placeholder="例如 2024，可留空",
        )
        new_start = c2.number_input(
            "起始页",
            min_value=1,
            max_value=max_page,
            value=1,
            step=1,
            key=f"paper_new_start_{pdf_id}",
        )
        new_end = c3.number_input(
            "结束页",
            min_value=1,
            max_value=max_page,
            value=1,
            step=1,
            key=f"paper_new_end_{pdf_id}",
        )
        new_notes = st.text_area(
            "备注（可选）", key=f"paper_new_notes_{pdf_id}", height=70
        )
        create = st.form_submit_button("创建试卷", type="primary")
    if create:
        try:
            paper = paper_service.create_paper(
                course_id,
                pdf_id,
                new_name,
                year=new_year,
                page_start=new_start,
                page_end=new_end,
                notes=new_notes,
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"创建试卷失败：{exc}")
        else:
            st.session_state["paper_flash"] = (
                f"已创建试卷「{paper['name']}」"
                f"（{paper['page_start']}-{paper['page_end']} 页）。请查看待关联题目后再关联。"
            )
            st.rerun()

    if not papers:
        st.info("当前 PDF 还没有试卷。请创建第一套试卷并设置页码范围。")
        return

    st.markdown("**现有试卷**")
    paper_rows = []
    for p in papers:
        overlap_names = "、".join(
            f"{o['name']}({o['page_start']}-{o['page_end']}页)"
            for o in p.get("overlaps", [])
        )
        paper_rows.append(
            {
                "试卷名称": p["name"],
                "年份": p["year"] or "未填写",
                "起始页": p["page_start"],
                "结束页": p["page_end"],
                "关联题目数": p["question_count"],
                "备注": p["notes"] or "",
                "页码重叠": overlap_names or "无",
            }
        )
    st.dataframe(paper_rows, use_container_width=True)

    paper_map = {p["id"]: p for p in papers}
    select_key = f"paper_select_{pdf_id}"
    if st.session_state.get(select_key) not in paper_map:
        st.session_state.pop(select_key, None)
    selected_id = st.selectbox(
        "选择要管理或关联的试卷",
        options=list(paper_map.keys()),
        format_func=lambda pid: (
            f"{paper_map[pid]['name']}（{paper_map[pid]['year'] or '年份未填写'}，"
            f"{paper_map[pid]['page_start']}-{paper_map[pid]['page_end']} 页）"
        ),
        key=select_key,
    )
    paper = paper_map[selected_id]

    if paper.get("overlaps"):
        overlap_desc = "、".join(
            f"《{o['name']}》({o['page_start']}-{o['page_end']} 页)"
            for o in paper["overlaps"]
        )
        st.warning(
            f"当前试卷页码范围与其他试卷重叠：{overlap_desc}。"
            "系统不会自动覆盖题目归属；批量关联前必须明确确认。"
        )

    with st.form(f"paper_edit_{selected_id}"):
        edit_name = st.text_input(
            "修改试卷名称",
            value=paper["name"],
            key=f"paper_edit_name_{selected_id}",
        )
        e1, e2, e3 = st.columns(3)
        edit_year = e1.text_input(
            "修改年份（可留空）",
            value=paper["year"] or "",
            key=f"paper_edit_year_{selected_id}",
        )
        edit_start = e2.number_input(
            "修改起始页",
            min_value=1,
            max_value=max_page,
            value=int(paper["page_start"]),
            step=1,
            key=f"paper_edit_start_{selected_id}",
        )
        edit_end = e3.number_input(
            "修改结束页",
            min_value=1,
            max_value=max_page,
            value=int(paper["page_end"]),
            step=1,
            key=f"paper_edit_end_{selected_id}",
        )
        edit_notes = st.text_area(
            "修改备注（可选）",
            value=paper["notes"] or "",
            key=f"paper_edit_notes_{selected_id}",
            height=70,
        )
        save_paper = st.form_submit_button("保存试卷信息", type="primary")
    if save_paper:
        try:
            updated = paper_service.update_paper(
                selected_id,
                name=edit_name,
                year=edit_year,
                page_start=edit_start,
                page_end=edit_end,
                notes=edit_notes,
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"保存试卷信息失败：{exc}")
        else:
            st.session_state["paper_flash"] = (
                f"已保存试卷「{updated['name']}」的信息。"
                "修改页码范围不会自动改变已关联题目的归属。"
            )
            st.rerun()

    if st.button("删除空试卷", key=f"paper_delete_{selected_id}"):
        try:
            paper_service.delete_paper(selected_id)
        except Exception as exc:  # noqa: BLE001
            st.error(str(exc))
        else:
            st.session_state["paper_flash"] = (
                f"已删除空试卷「{paper['name']}」，题目不受影响。"
            )
            st.rerun()

    st.markdown("**按页码范围批量关联题目**")
    st.caption(
        "匹配规则：题目起止页与试卷起止页有交集即列入待关联列表；"
        "已有其他试卷归属的题目不会被静默覆盖。"
    )
    preview = paper_service.preview_paper_assignment(selected_id)
    counts = preview["counts"]
    if preview["missing_page_count"]:
        st.caption(
            f"另有 {preview['missing_page_count']} 道题目缺少起止页码，无法按页码范围匹配。"
        )
    if counts["total"] == 0:
        st.info("该试卷页码范围暂未匹配到题目。")
        return

    candidate_rows = [
        {
            "题号": c["question_no"] or "—",
            "题型": c["question_type"] or "未知",
            "题目页码": f"{c['page_start']}-{c['page_end']}",
            "当前试卷": c["current_paper_name"] or "未归属",
            "关联状态": _ASSIGN_STATUS_LABELS.get(c["status"], c["status"]),
        }
        for c in preview["candidates"]
    ]
    st.dataframe(candidate_rows, use_container_width=True)
    st.caption(
        f"共 {counts['total']} 道匹配题目：未归属 {counts['unassigned']} 道，"
        f"已属于本试卷 {counts['same_paper']} 道，归属冲突 {counts['conflict']} 道。"
    )

    overlap_exists = bool(preview["overlapping_papers"])
    confirm_overlap = False
    if overlap_exists:
        confirm_overlap = st.checkbox(
            "我已知晓当前试卷与其他试卷页码范围重叠，确认继续批量关联",
            key=f"paper_overlap_confirm_{selected_id}",
        )

    unassigned_ids = [
        c["id"] for c in preview["candidates"] if c["status"] == "unassigned"
    ]
    conflict_ids = [
        c["id"] for c in preview["candidates"] if c["status"] == "conflict"
    ]
    if unassigned_ids:
        if st.button(
            f"仅关联未归属题目（{len(unassigned_ids)} 道）",
            key=f"paper_assign_unassigned_{selected_id}",
            disabled=overlap_exists and not confirm_overlap,
            use_container_width=True,
        ):
            _run_batch_assign(
                selected_id, unassigned_ids, False, confirm_overlap
            )

    if conflict_ids:
        st.warning(
            f"有 {len(conflict_ids)} 道题已归属其他试卷。如改属到本试卷，需要明确确认；"
            "题目不会被删除，但原试卷归属会变更。"
        )
        confirm_conflict = st.checkbox(
            "确认将上述已归属其他试卷的题目改属到本试卷",
            key=f"paper_conflict_confirm_{selected_id}",
        )
        all_ids = unassigned_ids + conflict_ids
        if st.button(
            f"确认改属并关联（含冲突题目，共 {len(all_ids)} 道）",
            key=f"paper_assign_with_conflicts_{selected_id}",
            disabled=(overlap_exists and not confirm_overlap) or not confirm_conflict,
            use_container_width=True,
        ):
            _run_batch_assign(selected_id, all_ids, True, confirm_overlap)
