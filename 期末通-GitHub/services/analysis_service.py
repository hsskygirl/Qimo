# -*- coding: utf-8 -*-
"""
考情分析服务（第三模块）。

原则：
- 分析题准入严格复用 question_service.list_questions_for_analysis(pdf_id)；
- 所有统计数字由 Python/SQL 确定性计算，AI 只负责解释给定统计；
- 不预设学科、题型或知识点，所有维度来自实际数据；
- 试卷与年份只读取 exam_papers；未知年份不参与年份趋势；
- AI 调用受 max_input_tokens 限制，失败不影响确定性统计，旧成功结果保留。
"""
import hashlib
import json
import re
import unicodedata

from database import get_connection
from services import (
    ai_service,
    api_settings_service,
    course_service,
    paper_service,
    question_service,
)

ANALYSIS_VERSION = "exam-analysis-v1"
AI_PROMPT_VERSION = "exam-analysis-ai-v1"
AI_MAX_OUTPUT_TOKENS = 1200
AI_TEMPERATURE = 0.2
MAX_SAMPLE_QUESTIONS = 5
MAX_SAMPLE_STEM_CHARS = 160

_AUDIENCE_NOTE = "面向非计算机专业大学生的通用大学课程期末复习助手"

_AI_SYSTEM_PROMPT = f"""你是{_AUDIENCE_NOTE}的考情分析助手。你会收到程序计算的确定性统计（JSON）和少量题目摘要。
请只解释给定统计，不得修改、重算或编造任何数量、比例、份数、年份或分值。

硬性规则：
1. 引用数字必须与输入统计完全一致；不要输出新的统计表，不要更改统计结果。页面会独立展示程序计算的数字，以页面统计为准。
2. 不要假设课程学科，不要套用任何固定学科模板；只根据当前课程实际数据解读。
3. 不得保证某个知识点一定考，不得编造历年考题、考试规律或出题信息。
4. 必须指出数据局限：覆盖率、未知题型、未关联试卷、年份缺失、未人工确认的知识点、无法解析的分值等；不得把部分数据包装成完整结论。
5. 如果某项数据缺失或不足，明确写“数据不足/不适用”，不要猜测。
6. 结构使用中文 Markdown，建议包含：数据概况与局限、题型特点、高频知识点、跨试卷/年份变化（仅在有数据时）、分值情况（仅在有数据时）、优先复习建议。
7. 仅输出 Markdown 解读正文，不要输出 JSON 或与统计无关的客套话。"""


def _ratio(numerator, denominator) -> float:
    if not denominator:
        return 0.0
    return round(float(numerator) / float(denominator), 4)


def _clean_text(value) -> str:
    return str(value or "").strip()


def _paper_year(paper) -> str | None:
    if not paper:
        return None
    value = paper.get("year")
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _type_label(value) -> str:
    text = _clean_text(value)
    return text if text and text != "未知" else "未知"


def _has_type(value) -> bool:
    text = _clean_text(value)
    return bool(text and text != "未知")


def _excerpt(text, limit=MAX_SAMPLE_STEM_CHARS) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "…"


def parse_score_value(raw):
    """可靠地把分值转为数值；无法可靠转换返回 (None, 'invalid')。"""
    if raw is None:
        return None, "missing"
    text = unicodedata.normalize("NFKC", str(raw)).strip()
    if not text:
        return None, "missing"
    text = re.sub(r"\s+", "", text)
    match = re.fullmatch(r"(\d+(?:\.\d+)?)分?", text)
    if not match:
        return None, "invalid"
    try:
        value = float(match.group(1))
    except ValueError:
        return None, "invalid"
    if value < 0:
        return None, "invalid"
    return value, "numeric"


def _load_course_context(course_id) -> dict:
    """按既有服务读取课程、PDF、题目、知识点、试卷；分析题严格走既有准入函数。"""
    course = course_service.get_course(course_id)
    if course is None:
        raise ValueError("课程不存在或已被删除。")
    pdfs = course_service.list_pdfs(course_id)
    all_questions = []
    valid_questions = []
    papers_list = []
    papers_map = {}
    for pdf in pdfs:
        pdf_id = pdf["id"]
        all_questions.extend(question_service.list_questions(pdf_id))
        valid_questions.extend(question_service.list_questions_for_analysis(pdf_id))
        for paper in paper_service.list_papers(pdf_id):
            paper = dict(paper)
            papers_list.append(paper)
            papers_map[paper["id"]] = paper
    kps_by_q = {
        q["id"]: question_service.get_knowledge_points(q["id"]) for q in valid_questions
    }
    return {
        "course": course,
        "pdfs": pdfs,
        "all_questions": all_questions,
        "valid_questions": valid_questions,
        "papers": papers_list,
        "papers_map": papers_map,
        "kps_by_q": kps_by_q,
    }


def _type_distribution(questions) -> list:
    counts = {}
    for q in questions:
        label = _type_label(q.get("question_type"))
        counts[label] = counts.get(label, 0) + 1
    total = len(questions)
    rows = [
        {
            "question_type": label,
            "question_count": count,
            "ratio": _ratio(count, total),
        }
        for label, count in counts.items()
    ]
    rows.sort(key=lambda r: (-r["question_count"], r["question_type"]))
    return rows


def _aggregate_knowledge_points(valid_questions, kps_by_q, papers_map) -> list:
    """按规范化名称聚合；同题同知识点只计一次覆盖题数，关联记录数单独统计。"""
    groups = {}
    for q in valid_questions:
        per_q = {}
        for row in kps_by_q.get(q["id"], []):
            key = question_service.normalize_knowledge_point_name(row.get("knowledge_point"))
            if not key:
                continue
            display = question_service._clean_knowledge_point_name(row.get("knowledge_point"))
            group = groups.setdefault(
                key,
                {
                    "knowledge_point": display,
                    "question_ids": set(),
                    "paper_ids": set(),
                    "years": set(),
                    "ai_question_ids": set(),
                    "manual_question_ids": set(),
                    "confirmed_question_ids": set(),
                    "association_count": 0,
                    "verified_association_count": 0,
                },
            )
            if not group["knowledge_point"]:
                group["knowledge_point"] = display
            group["association_count"] += 1
            if row.get("verified"):
                group["verified_association_count"] += 1
            info = per_q.setdefault(key, {"sources": set(), "verified": False})
            info["sources"].add(row.get("source") or "manual")
            if row.get("verified"):
                info["verified"] = True
        for key, info in per_q.items():
            group = groups[key]
            group["question_ids"].add(q["id"])
            if "ai" in info["sources"]:
                group["ai_question_ids"].add(q["id"])
            if "manual" in info["sources"]:
                group["manual_question_ids"].add(q["id"])
            if info["verified"]:
                group["confirmed_question_ids"].add(q["id"])
            paper = papers_map.get(q.get("paper_id"))
            if paper:
                group["paper_ids"].add(paper["id"])
                year = _paper_year(paper)
                if year:
                    group["years"].add(year)

    valid_count = len(valid_questions)
    result = []
    for group in groups.values():
        q_count = len(group["question_ids"])
        years = sorted(group["years"])
        result.append(
            {
                "knowledge_point": group["knowledge_point"],
                "association_count": group["association_count"],
                "duplicate_association_count": max(
                    0, group["association_count"] - q_count
                ),
                "question_count": q_count,
                "ratio": _ratio(q_count, valid_count),
                "paper_count": len(group["paper_ids"]),
                "year_count": len(years),
                "years": years,
                "ai_question_count": len(group["ai_question_ids"]),
                "manual_question_count": len(group["manual_question_ids"]),
                "confirmed_question_count": len(group["confirmed_question_ids"]),
                "verified_association_count": group["verified_association_count"],
                "cross_year": len(years) >= 2,
            }
        )
    result.sort(
        key=lambda r: (-r["question_count"], -r["association_count"], r["knowledge_point"])
    )
    return result


def _build_data_signature(course_id, valid_questions, kps_by_q, papers_list) -> str:
    signature_payload = {
        "analysis_version": ANALYSIS_VERSION,
        "course_id": course_id,
        "questions": [
            {
                "id": q["id"],
                "stem": _clean_text(q.get("stem")),
                "question_type": _clean_text(q.get("question_type")),
                "score": q.get("score"),
                "paper_id": q.get("paper_id"),
                "page_start": q.get("page_start"),
                "page_end": q.get("page_end"),
                "knowledge_points": sorted(
                    [
                        {
                            "knowledge_point": _clean_text(kp.get("knowledge_point")),
                            "source": kp.get("source"),
                            "verified": bool(kp.get("verified")),
                            "confidence": kp.get("confidence"),
                            "importance": kp.get("importance"),
                        }
                        for kp in kps_by_q.get(q["id"], [])
                        if _clean_text(kp.get("knowledge_point"))
                    ],
                    key=lambda x: (
                        question_service.normalize_knowledge_point_name(
                            x["knowledge_point"]
                        ),
                        x["source"] or "",
                        bool(x["verified"]),
                        -1.0 if x["confidence"] is None else float(x["confidence"]),
                        x["importance"] or "",
                    ),
                ),
            }
            for q in sorted(valid_questions, key=lambda x: x["id"])
        ],
        "papers": [
            {
                "id": p["id"],
                "pdf_id": p.get("pdf_id"),
                "name": p.get("name"),
                "year": p.get("year"),
                "page_start": p.get("page_start"),
                "page_end": p.get("page_end"),
            }
            for p in sorted(papers_list, key=lambda x: x["id"])
        ],
    }
    raw = json.dumps(signature_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _sample_questions(valid_questions, kps_by_q, papers_map, kp_stats) -> list:
    targets = [
        question_service.normalize_knowledge_point_name(kp["knowledge_point"])
        for kp in kp_stats[:10]
    ]
    chosen = []
    seen = set()
    ordered = sorted(
        valid_questions,
        key=lambda q: (
            q.get("paper_id") or 0,
            q.get("page_start") or 0,
            q.get("order_index") or 0,
            q["id"],
        ),
    )
    for target in targets:
        for q in ordered:
            if q["id"] in seen:
                continue
            keys = {
                question_service.normalize_knowledge_point_name(kp.get("knowledge_point"))
                for kp in kps_by_q.get(q["id"], [])
            }
            if target and target in keys:
                chosen.append(q)
                seen.add(q["id"])
                break
        if len(chosen) >= MAX_SAMPLE_QUESTIONS:
            break
    if len(chosen) < MAX_SAMPLE_QUESTIONS:
        for q in ordered:
            if q["id"] in seen:
                continue
            chosen.append(q)
            seen.add(q["id"])
            if len(chosen) >= MAX_SAMPLE_QUESTIONS:
                break

    samples = []
    for q in chosen:
        paper = papers_map.get(q.get("paper_id"))
        names = []
        seen_names = set()
        for kp in kps_by_q.get(q["id"], []):
            key = question_service.normalize_knowledge_point_name(kp.get("knowledge_point"))
            if key and key not in seen_names:
                seen_names.add(key)
                names.append(question_service._clean_knowledge_point_name(kp.get("knowledge_point")))
        samples.append(
            {
                "question_id": q["id"],
                "question_no": q.get("question_no") or "",
                "question_type": _type_label(q.get("question_type")),
                "paper_name": paper.get("name") if paper else None,
                "year": _paper_year(paper) if paper else None,
                "page_start": q.get("page_start"),
                "page_end": q.get("page_end"),
                "stem_excerpt": _excerpt(q.get("stem")),
                "knowledge_points": names[:8],
            }
        )
    return samples


def compute_course_analysis(course_id) -> dict:
    """确定性计算课程考情统计，不调用 AI、不写数据库。"""
    ctx = _load_course_context(course_id)
    course = ctx["course"]
    all_questions = ctx["all_questions"]
    valid_questions = ctx["valid_questions"]
    papers_list = ctx["papers"]
    papers_map = ctx["papers_map"]
    kps_by_q = ctx["kps_by_q"]

    valid_count = len(valid_questions)
    total_count = len(all_questions)
    needs_review_count = sum(
        1
        for q in all_questions
        if q.get("needs_review") or q.get("status") == question_service.STATUS_NEEDS_REVIEW
    )
    cleared_count = sum(
        1
        for q in all_questions
        if (q.get("content_status") or question_service.CONTENT_STATUS_VALID)
        == question_service.CONTENT_STATUS_CLEARED
    )
    draft_count = sum(
        1 for q in all_questions if q.get("status") == question_service.STATUS_DRAFT
    )

    valid_with_type = sum(1 for q in valid_questions if _has_type(q.get("question_type")))
    valid_with_kp = sum(1 for q in valid_questions if kps_by_q.get(q["id"]))
    valid_with_verified_kp = sum(
        1
        for q in valid_questions
        if any(bool(kp.get("verified")) for kp in kps_by_q.get(q["id"], []))
    )
    valid_with_paper = sum(
        1 for q in valid_questions if q.get("paper_id") in papers_map
    )
    valid_with_known_year = sum(
        1
        for q in valid_questions
        if q.get("paper_id") in papers_map
        and _paper_year(papers_map.get(q["paper_id"])) is not None
    )
    valid_without_paper = valid_count - valid_with_paper
    valid_paper_without_year = valid_with_paper - valid_with_known_year

    kp_stats = _aggregate_knowledge_points(valid_questions, kps_by_q, papers_map)
    kp_association_total = sum(kp["association_count"] for kp in kp_stats)
    kp_verified_association_total = sum(
        kp["verified_association_count"] for kp in kp_stats
    )
    kp_covered_questions = sum(1 for q in valid_questions if kps_by_q.get(q["id"]))

    # 试卷级统计
    paper_valid_questions = {p["id"]: [] for p in papers_list}
    for q in valid_questions:
        pid = q.get("paper_id")
        if pid in paper_valid_questions:
            paper_valid_questions[pid].append(q)
    paper_kp_groups = {}
    for p in papers_list:
        groups = {}
        for q in paper_valid_questions.get(p["id"], []):
            per_q = {}
            for row in kps_by_q.get(q["id"], []):
                key = question_service.normalize_knowledge_point_name(row.get("knowledge_point"))
                if not key:
                    continue
                if not per_q.get(key):
                    per_q[key] = question_service._clean_knowledge_point_name(
                        row.get("knowledge_point")
                    )
            for key, name in per_q.items():
                group = groups.setdefault(key, {"knowledge_point": name, "question_ids": set()})
                group["question_ids"].add(q["id"])
        paper_kp_groups[p["id"]] = [
            {
                "knowledge_point": g["knowledge_point"],
                "question_count": len(g["question_ids"]),
            }
            for g in sorted(
                groups.values(), key=lambda x: (-len(x["question_ids"]), x["knowledge_point"])
            )
        ]

    paper_stats = []
    for p in sorted(
        papers_list,
        key=lambda x: (x.get("pdf_id") or 0, x.get("page_start") or 0, x["id"]),
    ):
        p_qs = paper_valid_questions.get(p["id"], [])
        paper_stats.append(
            {
                "paper_id": p["id"],
                "name": p.get("name") or "",
                "year": _paper_year(p),
                "pdf_id": p.get("pdf_id"),
                "page_start": p.get("page_start"),
                "page_end": p.get("page_end"),
                "total_question_count": int(p.get("question_count") or 0),
                "valid_question_count": len(p_qs),
                "question_type_distribution": _type_distribution(p_qs),
                "knowledge_points": paper_kp_groups.get(p["id"], []),
            }
        )

    # 年份分析：只使用 exam_papers.year，未知不参与趋势
    year_groups = {}
    for paper in paper_stats:
        year = paper["year"]
        if not year:
            continue
        g = year_groups.setdefault(
            year,
            {
                "year": year,
                "paper_ids": set(),
                "valid_question_count": 0,
                "kp_keys": set(),
            },
        )
        g["paper_ids"].add(paper["paper_id"])
        g["valid_question_count"] += paper["valid_question_count"]
        for kp in paper["knowledge_points"]:
            g["kp_keys"].add(question_service.normalize_knowledge_point_name(kp["knowledge_point"]))
    known_years = [
        {
            "year": g["year"],
            "paper_count": len(g["paper_ids"]),
            "valid_question_count": g["valid_question_count"],
            "knowledge_point_count": len(g["kp_keys"]),
        }
        for g in sorted(year_groups.values(), key=lambda x: x["year"])
    ]
    cross_year_kps = [kp for kp in kp_stats if kp["cross_year"]]
    unknown_year_papers = sum(1 for p in paper_stats if not p["year"])
    year_analysis = {
        "known_years": known_years,
        "known_year_count": len(known_years),
        "unknown_year_paper_count": unknown_year_papers,
        "unknown_year_valid_question_count": valid_paper_without_year,
        "unlinked_valid_question_count": valid_without_paper,
        "cross_year_knowledge_points": cross_year_kps,
        "has_cross_year_data": bool(cross_year_kps),
        "has_year_data": bool(known_years),
    }

    # 分值统计：只统计可可靠转数值的分值；按题目计一次，不向知识点重复分摊
    score_numeric = 0
    score_missing = 0
    score_invalid = 0
    score_values = []
    invalid_score_examples = []
    type_score = {}
    for q in valid_questions:
        value, status = parse_score_value(q.get("score"))
        label = _type_label(q.get("question_type"))
        row = type_score.setdefault(
            label,
            {"question_type": label, "numeric_score_question_count": 0, "score_sum": 0.0},
        )
        if status == "numeric":
            score_numeric += 1
            score_values.append(value)
            row["numeric_score_question_count"] += 1
            row["score_sum"] += value
        elif status == "missing":
            score_missing += 1
        else:
            score_invalid += 1
            if len(invalid_score_examples) < 10:
                invalid_score_examples.append(
                    {
                        "question_id": q["id"],
                        "question_no": q.get("question_no") or "",
                        "question_type": label,
                        "raw_score": q.get("score"),
                    }
                )
    score_by_type = []
    for row in sorted(type_score.values(), key=lambda x: x["question_type"]):
        count = row["numeric_score_question_count"]
        score_by_type.append(
            {
                "question_type": row["question_type"],
                "numeric_score_question_count": count,
                "total_score": round(row["score_sum"], 4) if count else 0.0,
                "mean_score": round(row["score_sum"] / count, 4) if count else None,
            }
        )
    score_analysis = {
        "valid_question_count": valid_count,
        "numeric_score_question_count": score_numeric,
        "missing_score_question_count": score_missing,
        "invalid_score_question_count": score_invalid,
        "coverage_ratio": _ratio(score_numeric, valid_count),
        "total_score": round(sum(score_values), 4) if score_values else None,
        "mean_score": round(sum(score_values) / len(score_values), 4)
        if score_values
        else None,
        "min_score": round(min(score_values), 4) if score_values else None,
        "max_score": round(max(score_values), 4) if score_values else None,
        "by_question_type": score_by_type,
        "invalid_score_examples": invalid_score_examples,
        "score_allocation_note": "分值按题目统计一次；多知识点题目不向各知识点重复分摊分值。",
    }

    completeness = {
        "question_type": {
            "covered": valid_with_type,
            "total": valid_count,
            "ratio": _ratio(valid_with_type, valid_count),
        },
        "knowledge_point": {
            "covered": valid_with_kp,
            "total": valid_count,
            "ratio": _ratio(valid_with_kp, valid_count),
        },
        "paper": {
            "covered": valid_with_paper,
            "total": valid_count,
            "ratio": _ratio(valid_with_paper, valid_count),
        },
        "paper_year": {
            "covered": valid_with_known_year,
            "total": valid_count,
            "ratio": _ratio(valid_with_known_year, valid_count),
        },
        "knowledge_point_confirmation": {
            "verified_associations": kp_verified_association_total,
            "total_associations": kp_association_total,
            "ratio": _ratio(kp_verified_association_total, kp_association_total),
            "verified_questions": valid_with_verified_kp,
            "questions_with_knowledge_point": kp_covered_questions,
        },
    }

    limitations = []
    if valid_count == 0:
        limitations.append(
            "没有符合分析条件的有效题目（需已确认、内容有效且题干非空）。请先完成题目确认与复核。"
        )
    else:
        if valid_with_kp == 0:
            limitations.append(
                "有效题目均未保存知识点，仅展示题型等基础统计；请先批量识别知识点。"
            )
        if valid_with_paper == 0:
            limitations.append(
                "有效题目均未关联试卷，无法进行跨试卷分析和年份趋势分析。"
            )
        elif valid_with_known_year == 0:
            limitations.append(
                "已关联试卷，但试卷年份均为空或未填写，无法进行年份趋势和跨年重复考点分析；系统不会猜测年份。"
            )
        if valid_without_paper > 0:
            limitations.append(
                f"有 {valid_without_paper} 道有效题目未关联试卷，跨试卷/年份统计仅覆盖已关联试卷的有效题目。"
            )
        if valid_paper_without_year > 0:
            limitations.append(
                f"有 {valid_paper_without_year} 道已关联试卷的有效题目所在试卷年份为空，未参与年份统计。"
            )
        if 0 < valid_with_kp < valid_count:
            limitations.append(
                f"有 {valid_count - valid_with_kp} 道有效题目未保存知识点，涉及知识点的统计仅覆盖有知识点的题目。"
            )
        if valid_with_type < valid_count:
            limitations.append(
                f"有 {valid_count - valid_with_type} 道有效题目题型为空或未知，已单独归类为「未知」，未作猜测。"
            )
        if kp_association_total > 0 and kp_verified_association_total < kp_association_total:
            limitations.append(
                f"知识点关联记录 {kp_association_total} 条中，仅 {kp_verified_association_total} 条已人工确认；统计包含未确认的 AI 识别结果。"
            )
        if score_invalid > 0:
            limitations.append(
                f"有 {score_invalid} 道有效题目的分值无法可靠解析，未参与分值统计。"
            )

    if valid_count == 0:
        case = "A"
        case_label = "没有有效题目"
    elif valid_with_kp == 0:
        case = "B"
        case_label = "有有效题目，但没有知识点"
    elif valid_with_paper == 0:
        case = "C"
        case_label = "有效题目尚未关联试卷"
    elif valid_with_known_year == 0:
        case = "D"
        case_label = "已关联试卷，但年份为空"
    elif (
        valid_without_paper > 0
        or valid_paper_without_year > 0
        or valid_with_kp < valid_count
        or valid_with_type < valid_count
    ):
        case = "E"
        case_label = "部分题目字段缺失，数据不完整"
    else:
        case = "complete"
        case_label = "关键数据完整"

    type_distribution = _type_distribution(valid_questions)
    sample_questions = _sample_questions(
        valid_questions, kps_by_q, papers_map, kp_stats
    )
    data_signature = _build_data_signature(
        course_id, valid_questions, kps_by_q, papers_list
    )

    return {
        "course_id": course_id,
        "course_name": course.get("name") or "",
        "analysis_version": ANALYSIS_VERSION,
        "data_signature": data_signature,
        "total_question_count": total_count,
        "valid_question_count": valid_count,
        "needs_review_question_count": needs_review_count,
        "cleared_question_count": cleared_count,
        "draft_question_count": draft_count,
        "valid_with_question_type_count": valid_with_type,
        "valid_with_knowledge_point_count": valid_with_kp,
        "valid_with_verified_knowledge_point_count": valid_with_verified_kp,
        "valid_with_paper_count": valid_with_paper,
        "valid_with_known_year_count": valid_with_known_year,
        "unlinked_valid_question_count": valid_without_paper,
        "valid_paper_without_year_count": valid_paper_without_year,
        "knowledge_point_association_count": kp_association_total,
        "knowledge_point_verified_association_count": kp_verified_association_total,
        "knowledge_point_covered_question_count": kp_covered_questions,
        "paper_total_count": len(papers_list),
        "paper_with_year_count": sum(1 for p in papers_list if _paper_year(p)),
        "case": case,
        "case_label": case_label,
        "limitations": limitations,
        "completeness": completeness,
        "question_type_distribution": type_distribution,
        "knowledge_points": kp_stats,
        "papers": paper_stats,
        "year_analysis": year_analysis,
        "score_analysis": score_analysis,
        "sample_questions": sample_questions,
    }


def _input_limit(settings) -> int:
    try:
        return int((settings or {}).get("max_input_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def build_analysis_hash(stats: dict, model: str, max_input_tokens: int) -> str:
    payload = {
        "stats": stats,
        "model": (model or "").strip(),
        "max_input_tokens": int(max_input_tokens or 0),
        "prompt_version": AI_PROMPT_VERSION,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _compact_kp_for_ai(kp: dict) -> dict:
    return {
        "knowledge_point": kp["knowledge_point"],
        "association_count": kp["association_count"],
        "question_count": kp["question_count"],
        "ratio": kp["ratio"],
        "paper_count": kp["paper_count"],
        "year_count": kp["year_count"],
        "years": kp["years"],
        "ai_question_count": kp["ai_question_count"],
        "manual_question_count": kp["manual_question_count"],
        "confirmed_question_count": kp["confirmed_question_count"],
        "cross_year": kp["cross_year"],
    }


def _build_ai_payload(
    stats: dict,
    *,
    kp_limit: int,
    cross_limit: int,
    paper_limit: int,
    sample_limit: int,
) -> dict:
    kp_all = stats["knowledge_points"]
    cross_all = stats["year_analysis"]["cross_year_knowledge_points"]
    papers_all = stats["papers"]
    kp_rows = kp_all[:kp_limit] if kp_limit > 0 else []
    cross_rows = cross_all[:cross_limit] if cross_limit > 0 else []
    paper_rows = papers_all[:paper_limit] if paper_limit > 0 else []
    score = stats["score_analysis"]
    year_analysis = stats["year_analysis"]
    return {
        "course_name": stats["course_name"],
        "analysis_version": stats["analysis_version"],
        "data_counts": {
            "total_question_count": stats["total_question_count"],
            "valid_question_count": stats["valid_question_count"],
            "needs_review_question_count": stats["needs_review_question_count"],
            "cleared_question_count": stats["cleared_question_count"],
            "valid_with_knowledge_point_count": stats["valid_with_knowledge_point_count"],
            "valid_with_paper_count": stats["valid_with_paper_count"],
            "valid_with_known_year_count": stats["valid_with_known_year_count"],
            "knowledge_point_association_count": stats["knowledge_point_association_count"],
            "knowledge_point_verified_association_count": stats[
                "knowledge_point_verified_association_count"
            ],
            "paper_total_count": stats["paper_total_count"],
            "paper_with_year_count": stats["paper_with_year_count"],
        },
        "data_case": stats["case"],
        "data_case_label": stats["case_label"],
        "completeness": stats["completeness"],
        "limitations": stats["limitations"],
        "question_type_distribution": stats["question_type_distribution"],
        "knowledge_points": [_compact_kp_for_ai(kp) for kp in kp_rows],
        "knowledge_points_total": len(kp_all),
        "knowledge_points_note": (
            f"仅列出按覆盖题目数排序的前 {len(kp_rows)} 个（共 {len(kp_all)} 个），完整统计见页面。"
        ),
        "papers": [
            {
                "paper_id": p["paper_id"],
                "name": p["name"],
                "year": p["year"],
                "page_start": p["page_start"],
                "page_end": p["page_end"],
                "total_question_count": p["total_question_count"],
                "valid_question_count": p["valid_question_count"],
                "question_type_distribution": p["question_type_distribution"],
                "knowledge_points": p["knowledge_points"][:10],
            }
            for p in paper_rows
        ],
        "papers_total": len(papers_all),
        "year_analysis": {
            "known_years": year_analysis["known_years"],
            "known_year_count": year_analysis["known_year_count"],
            "unknown_year_paper_count": year_analysis["unknown_year_paper_count"],
            "unknown_year_valid_question_count": year_analysis[
                "unknown_year_valid_question_count"
            ],
            "unlinked_valid_question_count": year_analysis["unlinked_valid_question_count"],
            "cross_year_knowledge_points": [
                _compact_kp_for_ai(kp) for kp in cross_rows
            ],
            "cross_year_knowledge_points_total": len(cross_all),
            "has_cross_year_data": year_analysis["has_cross_year_data"],
        },
        "score_analysis": {
            "valid_question_count": score["valid_question_count"],
            "numeric_score_question_count": score["numeric_score_question_count"],
            "missing_score_question_count": score["missing_score_question_count"],
            "invalid_score_question_count": score["invalid_score_question_count"],
            "coverage_ratio": score["coverage_ratio"],
            "total_score": score["total_score"],
            "mean_score": score["mean_score"],
            "min_score": score["min_score"],
            "max_score": score["max_score"],
            "by_question_type": score["by_question_type"],
            "score_allocation_note": score["score_allocation_note"],
        },
        "sample_questions": stats["sample_questions"][:sample_limit]
        if sample_limit > 0
        else [],
        "sample_questions_total_valid": stats["valid_question_count"],
        "sample_questions_note": "最多提供少量题目摘要作为辅助证据，不是完整题库。",
    }


def build_ai_messages(stats: dict, settings: dict) -> list:
    """按 max_input_tokens 构造 AI 解读消息；只发送统计与少量题目摘要。"""
    limit = _input_limit(settings)
    if limit <= 0:
        raise ai_service.AIServiceError(
            "API 设置中的最大输入 Token 数无效，请到左侧「API 设置」重新保存。"
        )
    system_message = {"role": "system", "content": _AI_SYSTEM_PROMPT}
    variants = [
        (20, 10, 20, 5),
        (12, 6, 12, 0),
        (6, 4, 6, 0),
        (3, 2, 3, 0),
    ]
    last_estimate = 0
    for kp_limit, cross_limit, paper_limit, sample_limit in variants:
        payload = _build_ai_payload(
            stats,
            kp_limit=kp_limit,
            cross_limit=cross_limit,
            paper_limit=paper_limit,
            sample_limit=sample_limit,
        )
        messages = [
            system_message,
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False, sort_keys=True),
            },
        ]
        last_estimate = ai_service.estimate_input_tokens(messages)
        if last_estimate <= limit:
            return messages
    raise ai_service.AIServiceError(
        f"考情统计内容较多，预计输入约 {last_estimate} tokens，超过已设置的最大输入 Token 数"
        f"（{limit}）。请到左侧「API 设置」调大上限后重试。"
    )


def _get_latest_success(course_id, data_hash):
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT * FROM analysis_runs
            WHERE course_id = ? AND data_hash = ? AND status = 'success'
              AND ai_interpretation IS NOT NULL AND TRIM(ai_interpretation) != ''
            ORDER BY id DESC LIMIT 1
            """,
            (course_id, data_hash),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _save_run(course_id, data_hash, stats, interpretation, model, status) -> int:
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO analysis_runs
                (course_id, data_hash, stats_json, ai_interpretation, model, status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                course_id,
                data_hash,
                json.dumps(stats, ensure_ascii=False, sort_keys=True),
                interpretation,
                model,
                status,
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_analysis_bundle(course_id) -> dict:
    """页面加载用：重新计算确定性统计并查找当前数据的最新成功缓存，不调用 AI。"""
    stats = compute_course_analysis(course_id)
    settings = api_settings_service.get_settings()
    model = (settings.get("model") or "").strip()
    input_limit = _input_limit(settings)
    data_hash = build_analysis_hash(stats, model, input_limit)
    cached = _get_latest_success(course_id, data_hash)
    return {
        "stats": stats,
        "data_hash": data_hash,
        "model": model,
        "max_input_tokens": input_limit,
        "ai_configured": api_settings_service.is_configured(settings),
        "cached_success": cached,
    }


def generate_ai_interpretation(course_id, force_refresh=False) -> dict:
    """生成/复用 AI 考情解读；失败不抛出到页面，保留历史成功记录。"""
    bundle = get_analysis_bundle(course_id)
    stats = bundle["stats"]
    data_hash = bundle["data_hash"]
    model = bundle["model"]
    cached = bundle["cached_success"]
    base = {
        "stats": stats,
        "data_hash": data_hash,
        "model": model,
        "cached": cached,
    }
    if stats["valid_question_count"] == 0:
        return {
            **base,
            "ai_interpretation": None,
            "ai_status": "not_applicable",
            "ai_error": "没有符合分析条件的有效题目，未生成 AI 解读。请先完成题目确认。",
            "run_id": None,
        }
    if cached is not None and not force_refresh:
        return {
            **base,
            "ai_interpretation": cached["ai_interpretation"],
            "ai_status": "cached",
            "ai_error": None,
            "run_id": cached["id"],
        }

    settings = api_settings_service.get_settings()
    if not api_settings_service.is_configured(settings):
        error = (
            "尚未配置 API，请先到左侧「API 设置」填写并保存 Base URL、API Key 和模型名称。"
        )
        if cached is not None:
            return {
                **base,
                "ai_interpretation": cached["ai_interpretation"],
                "ai_status": "cached_after_failure",
                "ai_error": error,
                "run_id": cached["id"],
            }
        return {
            **base,
            "ai_interpretation": None,
            "ai_status": "unavailable",
            "ai_error": error,
            "run_id": None,
        }

    try:
        messages = build_ai_messages(stats, settings)
        content = ai_service.chat_completion(
            messages,
            max_tokens=AI_MAX_OUTPUT_TOKENS,
            temperature=AI_TEMPERATURE,
        )
        if not isinstance(content, str) or not content.strip():
            raise ValueError("AI 未返回有效解读内容。")
        text = content.strip()
        run_id = _save_run(course_id, data_hash, stats, text, model, "success")
        return {
            **base,
            "ai_interpretation": text,
            "ai_status": "success",
            "ai_error": None,
            "run_id": run_id,
        }
    except Exception as exc:  # noqa: BLE001
        # 失败记录不覆盖历史成功；即使失败记录写入失败也不影响页面统计
        try:
            _save_run(course_id, data_hash, stats, None, model, "failed")
        except Exception:
            pass
        previous = cached if cached is not None else _get_latest_success(course_id, data_hash)
        error = str(exc) or "AI 解读生成失败，请稍后重试。"
        if previous is not None:
            return {
                **base,
                "cached": previous,
                "ai_interpretation": previous["ai_interpretation"],
                "ai_status": "cached_after_failure",
                "ai_error": error,
                "run_id": previous["id"],
            }
        return {
            **base,
            "ai_interpretation": None,
            "ai_status": "failed",
            "ai_error": error,
            "run_id": None,
        }


def get_knowledge_point_trace(course_id, knowledge_point) -> list:
    """按知识点名称返回关联的有效题目（与知识点考情统计同一准入/去重口径）。"""
    course = course_service.get_course(course_id)
    if course is None:
        raise ValueError("课程不存在或已被删除。")
    target_key = question_service.normalize_knowledge_point_name(knowledge_point)
    if not target_key:
        return []
    ctx = _load_course_context(course_id)
    result = []
    for q in ctx["valid_questions"]:
        rows = [
            kp
            for kp in ctx["kps_by_q"].get(q["id"], [])
            if question_service.normalize_knowledge_point_name(kp.get("knowledge_point"))
            == target_key
        ]
        if not rows:
            continue
        paper = ctx["papers_map"].get(q.get("paper_id"))
        sources = sorted({row.get("source") or "manual" for row in rows})
        if sources == ["manual"]:
            source_label = "人工"
        elif sources == ["ai"]:
            source_label = "AI"
        elif set(sources) == {"manual", "ai"}:
            source_label = "人工+AI"
        else:
            source_label = "、".join(sources)
        confidences = [
            float(row["confidence"])
            for row in rows
            if row.get("confidence") is not None
        ]
        result.append(
            {
                "question_id": q["id"],
                "question_no": q.get("question_no") or "",
                "question_type": q.get("question_type") or "未知",
                "stem_excerpt": _excerpt(q.get("stem"), 140),
                "paper_id": paper.get("id") if paper else None,
                "paper_name": paper.get("name") if paper else None,
                "year": _paper_year(paper) if paper else None,
                "page_start": q.get("page_start"),
                "page_end": q.get("page_end"),
                "knowledge_point": rows[0].get("knowledge_point") or knowledge_point,
                "source": source_label,
                "sources": sources,
                "confidence": round(max(confidences), 4) if confidences else None,
                "verified": any(bool(row.get("verified")) for row in rows),
                "association_count": len(rows),
            }
        )
    result.sort(
        key=lambda x: (
            x["year"] or "",
            x["paper_id"] or 0,
            x["page_start"] or 0,
            x["question_id"],
        )
    )
    return result
