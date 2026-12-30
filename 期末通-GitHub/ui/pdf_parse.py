# -*- coding: utf-8 -*-
"""
PDF 解析测试页面
- 选择课程中已上传的 PDF；
- 手动点击「开始识别」后逐页生成图片并做本地 OCR；
- 逐页查看原图与 OCR 文字；
- 单独查看识别失败 / 待复核的页面。
"""
import os

import streamlit as st

from services import course_service, pdf_service
from ui import navbar, paper_panel, placeholder, question_panel

_STATUS_LABELS = {
    "pending": "待识别",
    "done": "已识别",
    "review": "待复核",
    "failed": "识别失败（待复核）",
}


def _status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status or "未知")


def _format_confidence(value) -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def _render_page_content(page: dict) -> None:
    """渲染一页的原图、OCR 文字与状态信息。"""
    status = page["ocr_status"]
    img_path = pdf_service.get_page_image_path(page)

    if status == "failed":
        st.error(page.get("error_message") or "识别失败，已保留原图，待人工复核。")
    elif status == "review":
        st.warning(page.get("error_message") or "平均置信度较低，建议人工复核。")

    c1, c2 = st.columns([1, 1])
    with c1:
        if os.path.isfile(img_path):
            st.image(img_path, caption=f"第 {page['page_no']} 页原图")
        else:
            st.warning("页面图片不存在，请重新识别。")
    with c2:
        st.caption(
            f"状态：{_status_label(status)} · 平均置信度：{_format_confidence(page.get('ocr_confidence'))}"
            f" · 引擎：{page.get('ocr_engine') or '-'}"
        )
        if page.get("ocr_text"):
            st.text(page["ocr_text"])
        else:
            st.info("该页暂无 OCR 文字。")

    # 逐行明细（文字 + 置信度 + 坐标）
    lines = pdf_service.list_page_lines(page["id"])
    if lines:
        with st.expander("查看识别明细（逐行置信度与坐标）"):
            rows = []
            for line in lines:
                rows.append(
                    {
                        "行号": line["line_index"] + 1,
                        "文字": line["text"],
                        "置信度": round(float(line["confidence"] or 0), 3),
                        "坐标": line.get("box_json") or "",
                    }
                )
            st.dataframe(rows, use_container_width=True)


def render() -> None:
    course = navbar.get_current_course()
    if course is None:
        placeholder.render_no_course("PDF 解析")
        return

    st.header("PDF 解析")
    st.caption(
        f"课程：{course['name']}。本地 OCR 测试：仅识别文字，不调用任何付费 API，"
        "也不自动补全识别不出的内容。"
    )

    flash = st.session_state.pop("pdf_parse_flash", None)
    if flash:
        st.success(flash)

    pdfs = course_service.list_pdfs(course["id"])
    if not pdfs:
        st.info("该课程还没有上传真题 PDF。请先创建课程并上传 PDF。")
        return

    pdf_map = {p["id"]: p for p in pdfs}
    selected_id = st.selectbox(
        "选择要识别的 PDF",
        options=list(pdf_map.keys()),
        format_func=lambda pid: pdf_map[pid]["original_name"],
        key=f"pdf_parse_selected_{course['id']}",
    )
    pdf = pdf_map[selected_id]

    try:
        total_pages = pdf_service.get_pdf_page_count(pdf["id"])
    except Exception as exc:
        st.error(f"无法读取 PDF：{exc}")
        return
    st.caption(f"《{pdf['original_name']}》共 {total_pages} 页")

    pages = pdf_service.list_pages(pdf["id"])
    if pages:
        done = sum(1 for p in pages if p["ocr_status"] == "done")
        review = sum(1 for p in pages if p["ocr_status"] == "review")
        failed = sum(1 for p in pages if p["ocr_status"] == "failed")
        pending = sum(1 for p in pages if p["ocr_status"] == "pending")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("已识别", done)
        c2.metric("待复核", review)
        c3.metric("识别失败", failed)
        c4.metric("待识别", pending)
    else:
        st.caption("尚未开始识别，点击下方按钮开始生成页面图片并做 OCR。")

    force = st.checkbox(
        "重新识别已成功的页面（耗时较长）",
        value=False,
        key=f"pdf_parse_force_{pdf['id']}",
    )

    if st.button("开始识别", type="primary", key=f"pdf_parse_start_{pdf['id']}"):
        progress = st.progress(0, text="准备开始识别...")

        def _on_progress(info: dict) -> None:
            if info["stage"] == "render":
                frac = 0.15 * (info["current"] / max(info["total"], 1))
                progress.progress(
                    min(frac, 1.0),
                    text=f"正在生成页面图片（{info['current']}/{info['total']}）",
                )
            else:
                frac = 0.15 + 0.85 * (info["current"] / max(info["total"], 1))
                if info.get("status") == "skipped":
                    text = f"跳过已识别页面 {info['page_no']}（{info['current']}/{info['total']}）"
                else:
                    text = (
                        f"正在识别第 {info['page_no']} 页："
                        f"{_status_label(info.get('status'))}（{info['current']}/{info['total']}）"
                    )
                progress.progress(min(frac, 1.0), text=text)

        try:
            summary = pdf_service.parse_pdf(
                pdf["id"], force=force, progress_callback=_on_progress
            )
        except Exception as exc:
            st.error(f"解析失败：{exc}")
            pages = pdf_service.list_pages(pdf["id"])
        else:
            st.session_state["pdf_parse_flash"] = (
                f"识别完成：共 {summary['total']} 页，成功 {summary['done']} 页，"
                f"待复核 {summary['review']} 页，失败 {summary['failed']} 页，"
                f"跳过 {summary['skipped']} 页。"
            )
            st.rerun()

    with st.expander("📑 试卷与年份管理", expanded=False):
        paper_panel.render(pdf, total_pages)

    st.divider()

    tab_pages, tab_problem, tab_split = st.tabs(
        ["📄 逐页查看", "⚠️ 识别失败 / 待复核", "🧩 题目拆分"]
    )

    with tab_pages:
        if not pages:
            st.info("还没有页面结果。请点击「开始识别」。")
        else:
            page_map = {p["page_no"]: p for p in pages}
            selected_page_no = st.selectbox(
                "选择页码",
                options=list(page_map.keys()),
                format_func=lambda n: f"第 {n} 页 · {_status_label(page_map[n]['ocr_status'])}",
                key=f"pdf_parse_page_{pdf['id']}",
            )
            _render_page_content(page_map[selected_page_no])

    with tab_problem:
        problem_pages = [p for p in pages if p["ocr_status"] in ("failed", "review")]
        if not problem_pages:
            st.success("当前没有识别失败或待复核的页面。")
        else:
            st.caption(f"共 {len(problem_pages)} 页需要人工复核，原图均已保留。")
            for page in problem_pages:
                with st.expander(
                    f"第 {page['page_no']} 页 · {_status_label(page['ocr_status'])}",
                    expanded=True,
                ):
                    _render_page_content(page)

    with tab_split:
        question_panel.render(pdf)
