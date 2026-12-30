# -*- coding: utf-8 -*-
"""
考情分析页面（第三模块）。

- 确定性统计全部来自 analysis_service.compute_course_analysis；
- AI 仅解释统计，不参与数字计算；
- 数据不足时明确提示缺少什么以及下一步操作。
"""
import streamlit as st

from services import analysis_service
from ui import navbar, placeholder


def _pct(value) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def _num_text(value) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _run_generate(course_id, force_refresh=False) -> None:
    try:
        result = analysis_service.generate_ai_interpretation(
            course_id, force_refresh=force_refresh
        )
    except Exception as exc:  # noqa: BLE001
        st.session_state["analysis_error"] = (
            f"AI 考情解读暂不可用：{exc}（确定性统计不受影响）"
        )
        st.rerun()

    if result.get("ai_error"):
        suffix = ""
        if result.get("ai_interpretation"):
            suffix = "（已保留并显示上一次成功生成的结果）"
        else:
            suffix = "（确定性统计仍可正常查看）"
        st.session_state["analysis_error"] = f"AI 考情解读暂不可用：{result['ai_error']}{suffix}"
    elif result.get("ai_status") == "success":
        st.session_state["analysis_flash"] = (
            "AI 考情解读已生成并缓存（相同数据下次不会重复调用 API）。"
        )
    st.rerun()


def _render_completeness(stats: dict) -> None:
    comp = stats["completeness"]
    rows = [
        {
            "数据项": "题型",
            "已具备有效题目": comp["question_type"]["covered"],
            "分母": comp["question_type"]["total"],
            "覆盖率": _pct(comp["question_type"]["ratio"]),
        },
        {
            "数据项": "知识点",
            "已具备有效题目": comp["knowledge_point"]["covered"],
            "分母": comp["knowledge_point"]["total"],
            "覆盖率": _pct(comp["knowledge_point"]["ratio"]),
        },
        {
            "数据项": "试卷关联",
            "已具备有效题目": comp["paper"]["covered"],
            "分母": comp["paper"]["total"],
            "覆盖率": _pct(comp["paper"]["ratio"]),
        },
        {
            "数据项": "已知年份",
            "已具备有效题目": comp["paper_year"]["covered"],
            "分母": comp["paper_year"]["total"],
            "覆盖率": _pct(comp["paper_year"]["ratio"]),
        },
    ]
    st.dataframe(rows, use_container_width=True)
    conf = comp["knowledge_point_confirmation"]
    st.caption(
        f"知识点关联记录共 {conf['total_associations']} 条，已人工确认 "
        f"{conf['verified_associations']} 条（{_pct(conf['ratio'])}）；"
        f"有效题目中 {conf['questions_with_knowledge_point']} 道带知识点，"
        f"其中 {conf['verified_questions']} 道至少有一个已确认知识点。"
    )


def _render_type_distribution(stats: dict) -> None:
    rows = [
        {
            "题型": row["question_type"],
            "题目数量": row["question_count"],
            "占有效题目比例": _pct(row["ratio"]),
        }
        for row in stats["question_type_distribution"]
    ]
    st.dataframe(rows, use_container_width=True)
    st.caption(
        f"分母为有效题目 {stats['valid_question_count']} 道；题型来自实际数据，"
        "为空或标记为未知的题目统一归入「未知」，不猜测题型。"
    )


def _render_knowledge_points(stats: dict) -> None:
    kps = stats["knowledge_points"]
    if not kps:
        st.info(
            "暂无可用于分析的已保存知识点，当前仅展示基础统计。"
            "请先在题目详情中人工添加，或使用批量识别知识点功能。"
        )
        return
    rows = [
        {
            "知识点": kp["knowledge_point"],
            "覆盖题目数": kp["question_count"],
            "占有效题目比例": _pct(kp["ratio"]),
            "涉及试卷数": kp["paper_count"],
            "涉及年份数": kp["year_count"],
            "AI识别题数": kp["ai_question_count"],
            "人工确认题数": kp["confirmed_question_count"],
            "关联记录数": kp["association_count"],
        }
        for kp in kps
    ]
    st.dataframe(rows, use_container_width=True)
    st.caption(
        "同一道题关联多个知识点时，会分别计入各知识点的覆盖题目数，但不会当成多道题；"
        "同一题与同一知识点重复关联只计一次覆盖题目；关联记录数是数据库中的原始记录数，"
        "可能与覆盖题目数不同。未人工确认的 AI 知识点也会计入，请结合确认情况解读。"
    )


def _render_papers_and_years(stats: dict) -> None:
    papers = stats["papers"]
    year_analysis = stats["year_analysis"]
    if stats["valid_with_paper_count"] == 0:
        st.info(
            "有效题目尚未关联试卷，暂不能进行跨试卷或年份分析。"
            "请先在「PDF 解析 → 试卷与年份管理」创建试卷、设置页码并批量关联题目。"
        )
        return
    paper_rows = []
    for paper in papers:
        top_types = "、".join(
            f"{t['question_type']}({t['question_count']})"
            for t in paper["question_type_distribution"][:3]
        )
        top_kps = "、".join(
            kp["knowledge_point"] for kp in paper["knowledge_points"][:3]
        )
        paper_rows.append(
            {
                "试卷": paper["name"],
                "年份": paper["year"] or "未填写",
                "PDF页码": f"{paper['page_start']}-{paper['page_end']}",
                "有效题目数": paper["valid_question_count"],
                "关联题目总数": paper["total_question_count"],
                "主要题型": top_types or "—",
                "主要知识点": top_kps or "—",
            }
        )
    st.dataframe(paper_rows, use_container_width=True)
    st.caption("试卷信息以 exam_papers 为准；年份以 exam_papers.year 为准，不使用 PDF 文件名猜测。")
    if year_analysis["known_year_count"] == 0:
        st.info(
            "已关联试卷但试卷年份均为空或未填写，无法生成年份趋势或跨年重复考点；"
            "系统不会猜测年份。请在「试卷与年份管理」中填写年份后再查看。"
        )
        return
    year_rows = [
        {
            "年份": y["year"],
            "试卷数": y["paper_count"],
            "有效题目数": y["valid_question_count"],
            "知识点数": y["knowledge_point_count"],
        }
        for y in year_analysis["known_years"]
    ]
    st.markdown("**已知年份分布**")
    st.dataframe(year_rows, use_container_width=True)
    cross = year_analysis["cross_year_knowledge_points"]
    st.markdown("**跨年份重复考点**")
    if cross:
        cross_rows = [
            {
                "知识点": kp["knowledge_point"],
                "涉及年份数": kp["year_count"],
                "出现年份": "、".join(kp["years"]),
                "覆盖题目数": kp["question_count"],
            }
            for kp in cross
        ]
        st.dataframe(cross_rows, use_container_width=True)
        st.caption(
            "仅当同一知识点出现在 2 个及以上不同已知年份的试卷中，才列为跨年份重复考点；"
            "同一试卷多道题不重复计年份，未知年份不参与。"
        )
    else:
        st.info(
            "当前没有知识点在 2 个及以上不同已知年份的试卷中出现，"
            "暂不能判定为跨年份重复考点。"
        )
    if year_analysis["unlinked_valid_question_count"] or year_analysis["unknown_year_valid_question_count"]:
        st.caption(
            f"提示：未关联试卷的有效题目 {year_analysis['unlinked_valid_question_count']} 道，"
            f"已关联但年份未知的有效题目 {year_analysis['unknown_year_valid_question_count']} 道，"
            "以上统计仅覆盖有已知年份的数据。"
        )


def _render_scores(stats: dict) -> None:
    score = stats["score_analysis"]
    if score["numeric_score_question_count"] == 0:
        st.info(
            f"没有可可靠转换为数值的分值（缺失 {score['missing_score_question_count']} 道，"
            f"无法解析 {score['invalid_score_question_count']} 道），暂不进行分值统计。"
        )
        return
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        "可解析分值题数",
        f"{score['numeric_score_question_count']} / {score['valid_question_count']}",
    )
    c2.metric("有效题目总分", _num_text(score["total_score"]))
    c3.metric("平均分", _num_text(score["mean_score"]))
    c4.metric("分值覆盖率", _pct(score["coverage_ratio"]))
    rows = [
        {
            "题型": row["question_type"],
            "可解析分值题数": row["numeric_score_question_count"],
            "总分": _num_text(row["total_score"]),
            "平均分": _num_text(row["mean_score"]),
        }
        for row in score["by_question_type"]
    ]
    st.dataframe(rows, use_container_width=True)
    st.caption(
        f"统计范围：{score['valid_question_count']} 道有效题；可解析分值 "
        f"{score['numeric_score_question_count']} 道、缺失 "
        f"{score['missing_score_question_count']} 道、无法可靠解析 "
        f"{score['invalid_score_question_count']} 道。"
        "分值按题目计一次；多知识点题目不会向各知识点重复分摊整题分值。"
    )
    if score["invalid_score_examples"]:
        with st.expander("查看无法可靠解析的分值示例", expanded=False):
            st.dataframe(
                [
                    {
                        "题号": row["question_no"] or "—",
                        "题型": row["question_type"],
                        "原始分值": str(row["raw_score"]),
                    }
                    for row in score["invalid_score_examples"]
                ],
                use_container_width=True,
            )


def _render_ai_section(course_id, bundle) -> None:
    cached = bundle["cached_success"]
    if cached is not None:
        st.caption(
            f"以下为 AI 根据当前程序统计生成的解读（模型：{cached['model'] or '未知'}，"
            f"生成时间：{cached['created_at']}）。统计数字以本页表格为准；"
            "AI 不参与统计计算。相同数据会复用该缓存，不重复消耗 API。"
        )
        st.markdown(cached["ai_interpretation"])
        if bundle["ai_configured"]:
            if st.button(
                "重新生成 AI 解读",
                key=f"analysis_regen_{course_id}",
                use_container_width=False,
            ):
                _run_generate(course_id, force_refresh=True)
        else:
            st.caption("当前未配置 API；以上显示的是此前成功生成的缓存结果。")
        return

    if not bundle["ai_configured"]:
        st.warning(
            "AI 考情解读暂不可用：尚未配置 API。请先到左侧「API 设置」填写并保存 "
            "Base URL、API Key 和模型名称。下方仍会显示程序计算的统计和复习建议。"
        )
        return
    st.caption(
        f"当前模型：{bundle['model'] or '未知'}。点击按钮才会调用 API，"
        "发送内容仅为程序统计结果与少量题目摘要，不发送整份 PDF 或整个题库；"
        "结果会按当前数据缓存。"
    )
    if st.button(
        "生成 AI 考情解读",
        key=f"analysis_generate_{course_id}",
        type="primary",
        use_container_width=False,
    ):
        _run_generate(course_id, force_refresh=False)


def _render_review_advice(stats: dict) -> None:
    advice = []
    kps = stats["knowledge_points"]
    if kps:
        top = kps[:5]
        advice.append(
            "按覆盖有效题目数排序，优先复习这些知识点："
            + "；".join(
                f"{kp['knowledge_point']}（{kp['question_count']} 道，"
                f"占 {_pct(kp['ratio'])}）"
                for kp in top
            )
            + "。"
        )
    else:
        advice.append(
            "当前没有已保存知识点，建议先完成知识点识别与人工确认，再根据考点分布安排复习。"
        )
    if stats["valid_with_knowledge_point_count"] < stats["valid_question_count"]:
        missing = (
            stats["valid_question_count"] - stats["valid_with_knowledge_point_count"]
        )
        advice.append(f"还有 {missing} 道有效题目未保存知识点，建议补全后再评估考点覆盖。")
    if stats["valid_with_paper_count"] < stats["valid_question_count"]:
        missing = stats["valid_question_count"] - stats["valid_with_paper_count"]
        advice.append(f"还有 {missing} 道有效题目未关联试卷，建议整理试卷归属。")
    if stats["valid_with_known_year_count"] < stats["valid_question_count"]:
        missing = (
            stats["valid_question_count"] - stats["valid_with_known_year_count"]
        )
        advice.append(
            f"还有 {missing} 道有效题目缺少已知试卷年份；补齐前不做跨年份趋势结论。"
        )
    conf = stats["completeness"]["knowledge_point_confirmation"]
    if conf["total_associations"] > conf["verified_associations"]:
        pending = conf["total_associations"] - conf["verified_associations"]
        advice.append(f"有 {pending} 条知识点关联记录尚未人工确认，建议先复核低置信度 AI 结果。")
    if stats["score_analysis"]["invalid_score_question_count"] > 0:
        advice.append(
            f"有 {stats['score_analysis']['invalid_score_question_count']} 道题分值无法解析，"
            "建议修正分值后重新分析。"
        )
    for item in advice:
        st.markdown(f"- {item}")
    st.caption(
        "以上为程序根据当前统计给出的复习建议；AI 解读部分仅作解释参考，不保证具体命题。"
    )


def _render_trace(course_id, stats: dict) -> None:
    kps = stats["knowledge_points"]
    if not kps:
        st.info("暂无知识点可用于原题溯源。请先识别或人工添加知识点。")
        return
    options = [kp["knowledge_point"] for kp in kps]
    selected = st.selectbox(
        "选择知识点查看关联题目",
        options=options,
        key=f"analysis_trace_kp_{course_id}",
    )
    try:
        trace = analysis_service.get_knowledge_point_trace(course_id, selected)
    except Exception as exc:  # noqa: BLE001
        st.error(f"原题溯源加载失败：{exc}")
        return
    if not trace:
        st.info("未找到关联的有效题目。")
        return
    rows = [
        {
            "题号": item["question_no"] or "—",
            "题型": item["question_type"] or "未知",
            "题目摘要": item["stem_excerpt"],
            "所属试卷": item["paper_name"] or "未归属试卷",
            "年份": item["year"] or "未填写",
            "PDF页码": (
                f"{item['page_start']}-{item['page_end']}"
                if item["page_start"] is not None
                else "—"
            ),
            "知识点来源": item["source"],
            "置信度": (
                f"{item['confidence']:.2f}"
                if item["confidence"] is not None
                else "—"
            ),
            "是否人工确认": "是" if item["verified"] else "否",
        }
        for item in trace
    ]
    st.dataframe(rows, use_container_width=True)
    st.caption(
        f"仅展示已确认、内容有效且题干非空的有效题目；该知识点共关联 {len(trace)} 道题。"
        "每道题只列一行，来源/置信度/确认状态按该题该知识点的关联记录汇总。"
    )


def render() -> None:
    course = navbar.get_current_course()
    if course is None:
        placeholder.render_no_course("考情分析")
        return

    st.header("考情分析")
    st.caption(
        f"课程：{course['name']}。所有统计数字由程序根据已确认且有效的题目计算，"
        "AI 仅负责解释统计；页面不会把推测当作确定结论。"
    )
    flash = st.session_state.pop("analysis_flash", None)
    if flash:
        st.success(flash)
    error = st.session_state.pop("analysis_error", None)
    if error:
        st.error(error)

    try:
        bundle = analysis_service.get_analysis_bundle(course["id"])
    except Exception as exc:  # noqa: BLE001
        st.error(f"考情分析加载失败：{exc}")
        return
    stats = bundle["stats"]

    st.subheader("1. 数据准备情况")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("课程题目总数", stats["total_question_count"])
    c2.metric("符合分析条件的有效题目", stats["valid_question_count"])
    c3.metric("待复核题目", stats["needs_review_question_count"])
    c4.metric("已清空正文题目", stats["cleared_question_count"])
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("有效题目已关联试卷", stats["valid_with_paper_count"])
    c2.metric("有效题目已保存知识点", stats["valid_with_knowledge_point_count"])
    c3.metric("有效题目已知试卷年份", stats["valid_with_known_year_count"])
    c4.metric("课程试卷总数 / 有年份", f"{stats['paper_total_count']} / {stats['paper_with_year_count']}")
    _render_completeness(stats)
    st.info(f"当前数据情况：{stats['case_label']}（情况 {stats['case']}）")
    if stats["limitations"]:
        with st.expander("查看数据限制与缺失提示", expanded=True):
            for item in stats["limitations"]:
                st.markdown(f"- {item}")

    if stats["valid_question_count"] == 0:
        st.warning(
            "没有符合分析条件的有效题目，无法生成考情结论。"
            "请先到「PDF 解析 → 题目拆分」完成题目人工确认（需已确认、内容有效且题干非空）。"
        )
        return

    st.subheader("2. 题型分布")
    _render_type_distribution(stats)
    st.subheader("3. 高频知识点")
    _render_knowledge_points(stats)
    st.subheader("4. 跨试卷、跨年份分析")
    _render_papers_and_years(stats)
    st.subheader("5. 分值分析")
    _render_scores(stats)
    st.subheader("6. AI 考情解读")
    _render_ai_section(course["id"], bundle)
    st.subheader("7. 复习建议")
    _render_review_advice(stats)
    st.subheader("8. 原题溯源")
    _render_trace(course["id"], stats)
