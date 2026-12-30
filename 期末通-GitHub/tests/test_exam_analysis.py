# -*- coding: utf-8 -*-
"""
考情分析服务测试（独立临时数据库，Mock AI，不触碰真实数据）。
覆盖需求测试条目 38-56 中的服务层内容及多学科模拟。
"""
import json
import os
import shutil
import sqlite3
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_exam_analysis")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_service,
    analysis_service,
    api_settings_service,
    course_service,
    paper_service,
    question_service,
)

TEST_KEY = "sk-analysis-secret-654321"


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_pdf(pages=5) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _make_course(name, pages=5):
    course = course_service.create_course(
        name, "小白", 30, 2, 100, 85, [FakePDF(f"{name}.pdf", _make_pdf(pages))]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    return course, pdf_id


def _add_question(
    course_id,
    pdf_id,
    *,
    no="1",
    qtype="选择题",
    stem="题干",
    score=None,
    page_start=1,
    page_end=1,
    status="confirmed",
    content_status="valid",
    needs_review=0,
    paper_id=None,
    paper_name="",
    year="",
    order_index=1,
):
    conn = database.get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO questions
                (course_id, pdf_id, paper_name, year, question_no, question_type,
                 stem, options_json, score, page_start, page_end, image_region_json,
                 status, content_status, kp_ai_hash, paper_id, needs_review, order_index)
            VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, '[]', ?, ?, NULL, ?, ?, ?)
            """,
            (
                course_id,
                pdf_id,
                paper_name,
                year,
                no,
                qtype,
                stem,
                score,
                page_start,
                page_end,
                status,
                content_status,
                paper_id,
                needs_review,
                order_index,
            ),
        )
        qid = cur.lastrowid
        conn.commit()
        return qid
    finally:
        conn.close()


def _add_paper(course_id, pdf_id, name, year, start, end):
    return paper_service.create_paper(
        course_id, pdf_id, name, year=year, page_start=start, page_end=end
    )


def _add_manual_kp(qid, name, importance="secondary"):
    return question_service.add_manual_knowledge_point(qid, name, importance)


def _add_ai_kps(qid, specs):
    """specs: [{'knowledge_point':..., 'importance':..., 'confidence':..., 'verified':?}]"""
    points = [
        {
            "knowledge_point": s["knowledge_point"],
            "importance": s.get("importance", "secondary"),
            "confidence": s.get("confidence", 0.8),
        }
        for s in specs
    ]
    question_service.replace_ai_knowledge_points(qid, points, "seed-hash-" + str(qid))
    for spec in specs:
        if spec.get("verified"):
            target = question_service.normalize_knowledge_point_name(spec["knowledge_point"])
            for kp in question_service.get_knowledge_points(qid):
                if (
                    question_service.normalize_knowledge_point_name(kp["knowledge_point"])
                    == target
                ):
                    question_service.confirm_knowledge_point(kp["id"])
                    break


def _raw_kp_insert(qid, name, source="manual", confidence=None, importance="secondary", verified=1):
    conn = database.get_connection()
    try:
        conn.execute(
            "INSERT INTO question_knowledge_points "
            "(question_id, knowledge_point, source, confidence, importance, verified) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (qid, name, source, confidence, importance, verified),
        )
        conn.commit()
    finally:
        conn.close()


def _configure_api(max_tokens=32000, model="test-model"):
    api_settings_service.save_settings(
        "https://api.example.com/v1", TEST_KEY, model, max_tokens
    )


def _run_rows(course_id):
    conn = database.get_connection()
    try:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM analysis_runs WHERE course_id = ? ORDER BY id ASC",
                (course_id,),
            ).fetchall()
        ]
    finally:
        conn.close()


def test_admission_rules_and_case_a():
    course, pdf_id = _make_course("准入规则")
    q_valid = _add_question(course["id"], pdf_id, no="1", qtype="证明题", stem="有效确认题")
    _add_question(
        course["id"], pdf_id, no="2", qtype="选择题", stem="draft题", status="draft"
    )
    _add_question(
        course["id"], pdf_id, no="3", qtype="简答题", stem="待复核题",
        status="needs_review", needs_review=1,
    )
    _add_question(
        course["id"], pdf_id, no="4", qtype="选择题", stem="",
        status="confirmed", content_status="cleared",
    )
    _add_question(
        course["id"], pdf_id, no="5", qtype="选择题", stem="   \n\t",
        status="confirmed", content_status="valid",
    )
    valid_ids = [q["id"] for q in question_service.list_questions_for_analysis(pdf_id)]
    assert valid_ids == [q_valid], "既有分析准入必须拒绝 draft/待复核/清空/空题干"
    stats = analysis_service.compute_course_analysis(course["id"])
    assert stats["total_question_count"] == 5
    assert stats["valid_question_count"] == 1
    assert stats["needs_review_question_count"] == 1
    assert stats["cleared_question_count"] == 1
    assert stats["draft_question_count"] == 1
    assert stats["valid_question_count"] == len(
        question_service.list_questions_for_analysis(pdf_id)
    )
    assert stats["case"] == "B"  # 有效题目存在但无知识点
    # 准入放宽检查：给 draft 添加知识点后仍不得进入统计
    _add_manual_kp(_add_question(
        course["id"], pdf_id, no="6", qtype="选择题", stem="draft带知识点", status="draft"
    ), "不应统计")
    stats2 = analysis_service.compute_course_analysis(course["id"])
    assert stats2["valid_question_count"] == 1
    assert all(kp["knowledge_point"] != "不应统计" for kp in stats2["knowledge_points"])

    # 情况 A：没有有效题目
    course_a, pdf_a = _make_course("情况A")
    _add_question(
        course_a["id"], pdf_a, no="1", stem="草稿题", status="draft"
    )
    _add_question(
        course_a["id"], pdf_a, no="2", stem="", status="confirmed",
        content_status="cleared",
    )
    stats_a = analysis_service.compute_course_analysis(course_a["id"])
    assert stats_a["valid_question_count"] == 0
    assert stats_a["case"] == "A"
    assert stats_a["question_type_distribution"] == []
    assert stats_a["knowledge_points"] == []
    assert any("没有符合分析条件的有效题目" in x for x in stats_a["limitations"])
    with patch.object(ai_service, "chat_completion") as mock_call:
        result = analysis_service.generate_ai_interpretation(course_a["id"])
        assert mock_call.call_count == 0
        assert result["ai_status"] == "not_applicable"
        assert result["ai_interpretation"] is None
    assert _run_rows(course_a["id"]) == []
    print("PASS 38/39 admission rules and no-valid-question case A")


def test_no_knowledge_points_case_b():
    course, pdf_id = _make_course("情况B")
    _add_question(course["id"], pdf_id, no="1", qtype="计算题", stem="题目一", score="5")
    _add_question(course["id"], pdf_id, no="2", qtype="未知", stem="题目二", score="5")
    _add_question(course["id"], pdf_id, no="3", qtype="", stem="题目三", score="5")
    stats = analysis_service.compute_course_analysis(course["id"])
    assert stats["valid_question_count"] == 3
    assert stats["valid_with_knowledge_point_count"] == 0
    assert stats["case"] == "B"
    assert stats["knowledge_points"] == []
    type_counts = {r["question_type"]: r["question_count"] for r in stats["question_type_distribution"]}
    assert type_counts == {"计算题": 1, "未知": 2}, type_counts
    assert any("知识点" in x for x in stats["limitations"])
    assert len(stats["question_type_distribution"]) == 2
    print("PASS 40 no-knowledge-point case B and type distribution")


def test_no_paper_case_c_and_unknown_year_case_d():
    # 情况 C：有效题有关联知识点但无试卷
    course_c, pdf_c = _make_course("情况C")
    q1 = _add_question(course_c["id"], pdf_c, no="1", qtype="选择题", stem="无试卷题")
    _add_manual_kp(q1, "动态知识点C")
    stats_c = analysis_service.compute_course_analysis(course_c["id"])
    assert stats_c["case"] == "C"
    assert stats_c["valid_with_paper_count"] == 0
    assert stats_c["papers"] == []
    assert stats_c["year_analysis"]["known_years"] == []
    assert stats_c["year_analysis"]["cross_year_knowledge_points"] == []
    assert any("未关联试卷" in x for x in stats_c["limitations"])

    # 情况 D：已关联试卷但年份为空；旧字段/文件名中的年份不得被采用
    course_d, pdf_d = _make_course("2023年高数")
    paper = _add_paper(course_d["id"], pdf_d, "2023年试卷名", None, 1, 2)
    q2 = _add_question(
        course_d["id"], pdf_d, no="1", qtype="证明题", stem="年份未知题",
        paper_id=paper["id"], paper_name="2023年试卷名", year="2023",
        page_start=1, page_end=2,
    )
    _add_manual_kp(q2, "动态知识点D")
    stats_d = analysis_service.compute_course_analysis(course_d["id"])
    assert stats_d["case"] == "D"
    assert stats_d["valid_with_paper_count"] == 1
    assert stats_d["valid_with_known_year_count"] == 0
    assert stats_d["year_analysis"]["known_years"] == []
    assert stats_d["year_analysis"]["unknown_year_valid_question_count"] == 1
    assert stats_d["year_analysis"]["cross_year_knowledge_points"] == []
    kp_d = stats_d["knowledge_points"][0]
    assert kp_d["paper_count"] == 1 and kp_d["year_count"] == 0 and kp_d["years"] == []
    assert any("年份" in x and "猜测" in x for x in stats_d["limitations"])
    print("PASS 41/42 no-paper case C and unknown-year case D (no year guessing)")


def test_partial_data_case_e():
    course, pdf_id = _make_course("情况E")
    p_known = _add_paper(course["id"], pdf_id, "2023卷", "2023", 1, 1)
    p_unknown = _add_paper(course["id"], pdf_id, "未知年份卷", None, 2, 2)
    q1 = _add_question(course["id"], pdf_id, no="1", qtype="计算题", stem="完整题",
                       paper_id=p_known["id"], order_index=1)
    _add_manual_kp(q1, "知识点一")
    q2 = _add_question(course["id"], pdf_id, no="2", qtype="证明题", stem="年份缺失题",
                       paper_id=p_unknown["id"], order_index=2)
    _add_manual_kp(q2, "知识点二")
    q3 = _add_question(course["id"], pdf_id, no="3", qtype="选择题", stem="试卷缺失题",
                       paper_id=None, order_index=3)
    _add_manual_kp(q3, "知识点三")
    _add_question(course["id"], pdf_id, no="4", qtype="简答题", stem="知识点缺失题",
                  paper_id=p_known["id"], order_index=4)
    stats = analysis_service.compute_course_analysis(course["id"])
    assert stats["valid_question_count"] == 4
    assert stats["case"] == "E"
    assert stats["valid_with_paper_count"] == 3
    assert stats["valid_with_known_year_count"] == 2
    assert stats["valid_with_knowledge_point_count"] == 3
    comp = stats["completeness"]
    assert comp["paper"]["covered"] == 3 and comp["paper"]["total"] == 4
    assert comp["paper_year"]["covered"] == 2 and comp["paper_year"]["total"] == 4
    assert comp["knowledge_point"]["covered"] == 3 and comp["knowledge_point"]["total"] == 4
    assert any("1 道有效题目未关联试卷" in x for x in stats["limitations"])
    assert any("1 道有效题目未保存知识点" in x for x in stats["limitations"])
    assert any("1 道已关联试卷的有效题目所在试卷年份为空" in x for x in stats["limitations"])
    print("PASS 43/52 partial data case E and coverage ratios")


def test_multi_and_duplicate_knowledge_points():
    course, pdf_id = _make_course("多知识点")
    qid = _add_question(course["id"], pdf_id, no="1", qtype="综合题", stem="一题多知识点")
    _add_manual_kp(qid, "知识点A")
    _add_manual_kp(qid, "知识点B")
    _add_manual_kp(qid, "知识点A", "primary")  # 同名只保留一条，常见走服务去重
    _raw_kp_insert(qid, " 知识点A ", source="manual", verified=1)  # 模拟历史重复记录
    stats = analysis_service.compute_course_analysis(course["id"])
    assert stats["valid_question_count"] == 1
    kp_map = {kp["knowledge_point"]: kp for kp in stats["knowledge_points"]}
    assert set(kp_map) == {"知识点A", "知识点B"}
    a = kp_map["知识点A"]
    assert a["question_count"] == 1, "同题同知识点只能计一次覆盖题目"
    assert a["ratio"] == 1.0
    assert a["association_count"] == 2, "关联记录数区分于覆盖题目数"
    assert a["duplicate_association_count"] == 1
    assert a["confirmed_question_count"] == 1
    assert kp_map["知识点B"]["question_count"] == 1
    assert stats["valid_with_knowledge_point_count"] == 1
    assert stats["knowledge_point_association_count"] == 3
    print("PASS 44/45 multi-KP per question and duplicate association dedupe")


def test_cross_paper_and_year_analysis():
    course, pdf_id = _make_course("跨年分析")
    p23 = _add_paper(course["id"], pdf_id, "2023卷", "2023", 1, 1)
    p24 = _add_paper(course["id"], pdf_id, "2024卷", "2024", 2, 2)
    p_unknown = _add_paper(course["id"], pdf_id, "未知年份卷", None, 3, 3)
    q1 = _add_question(course["id"], pdf_id, no="1", qtype="计算题", stem="题1",
                       paper_id=p23["id"], order_index=1)
    _add_manual_kp(q1, "跨年考点")
    q2 = _add_question(course["id"], pdf_id, no="2", qtype="证明题", stem="题2",
                       paper_id=p24["id"], order_index=2)
    _add_manual_kp(q2, "跨年考点")
    q3 = _add_question(course["id"], pdf_id, no="3", qtype="选择题", stem="题3",
                       paper_id=p23["id"], order_index=3)
    _add_manual_kp(q3, "同年考点")
    q4 = _add_question(course["id"], pdf_id, no="4", qtype="选择题", stem="题4",
                       paper_id=p23["id"], order_index=4)
    _add_manual_kp(q4, "同年考点")
    q5 = _add_question(course["id"], pdf_id, no="5", qtype="简答题", stem="题5",
                       paper_id=p_unknown["id"], order_index=5)
    _add_manual_kp(q5, "跨年考点")
    stats = analysis_service.compute_course_analysis(course["id"])
    kp_map = {kp["knowledge_point"]: kp for kp in stats["knowledge_points"]}
    cross = kp_map["跨年考点"]
    assert cross["question_count"] == 3
    assert cross["paper_count"] == 3
    assert cross["year_count"] == 2 and cross["years"] == ["2023", "2024"]
    assert cross["cross_year"] is True
    same = kp_map["同年考点"]
    assert same["question_count"] == 2
    assert same["paper_count"] == 1, "同一试卷多题不得计为多套试卷"
    assert same["year_count"] == 1, "同一试卷多题不得计为多个年份"
    assert same["cross_year"] is False
    ya = stats["year_analysis"]
    assert [y["year"] for y in ya["known_years"]] == ["2023", "2024"]
    year_map = {y["year"]: y for y in ya["known_years"]}
    assert year_map["2023"]["paper_count"] == 1
    assert year_map["2023"]["valid_question_count"] == 3  # q1/q3/q4
    assert year_map["2024"]["valid_question_count"] == 1
    assert ya["unknown_year_valid_question_count"] == 1
    assert ya["unknown_year_paper_count"] == 1
    cross_names = [kp["knowledge_point"] for kp in ya["cross_year_knowledge_points"]]
    assert cross_names == ["跨年考点"], cross_names
    assert stats["papers"] and len(stats["papers"]) == 3
    print("PASS 46 cross-paper/cross-year statistics with unknown year excluded")


def test_type_ratio_and_new_type():
    course, pdf_id = _make_course("题型占比")
    for i, qtype in enumerate(["计算题", "计算题", "证明题", "选择题", "未知", ""], start=1):
        _add_question(course["id"], pdf_id, no=str(i), qtype=qtype, stem=f"题{i}", order_index=i)
    stats = analysis_service.compute_course_analysis(course["id"])
    rows = {r["question_type"]: r for r in stats["question_type_distribution"]}
    assert rows["计算题"]["question_count"] == 2
    assert rows["计算题"]["ratio"] == round(2 / 6, 4)
    assert rows["证明题"]["question_count"] == 1
    assert rows["选择题"]["question_count"] == 1
    assert rows["未知"]["question_count"] == 2
    assert abs(sum(r["ratio"] for r in stats["question_type_distribution"]) - 1.0) < 1e-6

    course2, pdf2 = _make_course("新题型")
    qid = _add_question(course2["id"], pdf2, no="1", qtype="编程题", stem="实现一个函数")
    _add_manual_kp(qid, "算法复杂度")
    stats2 = analysis_service.compute_course_analysis(course2["id"])
    assert stats2["question_type_distribution"][0]["question_type"] == "编程题"
    assert stats2["case"] == "C"  # 有知识点但无试卷
    print("PASS 47 type distribution/ratio, unknown grouping and arbitrary new type")


def test_score_statistics_and_invalid_scores():
    course, pdf_id = _make_course("分值统计")
    q1 = _add_question(course["id"], pdf_id, no="1", qtype="计算题", stem="题1", score="10")
    _add_manual_kp(q1, "分值考点A")
    _add_manual_kp(q1, "分值考点B")
    _add_question(course["id"], pdf_id, no="2", qtype="计算题", stem="题2", score="2.5")
    _add_question(course["id"], pdf_id, no="3", qtype="证明题", stem="题3", score="3分")
    _add_question(course["id"], pdf_id, no="4", qtype="选择题", stem="题4", score="3-5分")
    _add_question(course["id"], pdf_id, no="5", qtype="简答题", stem="题5", score="abc")
    _add_question(course["id"], pdf_id, no="6", qtype="选择题", stem="题6", score="")
    _add_question(course["id"], pdf_id, no="7", qtype="选择题", stem="题7", score=None)
    stats = analysis_service.compute_course_analysis(course["id"])
    score = stats["score_analysis"]
    assert score["valid_question_count"] == 7
    assert score["numeric_score_question_count"] == 3
    assert score["invalid_score_question_count"] == 2
    assert score["missing_score_question_count"] == 2
    assert score["total_score"] == 15.5, "多知识点题目的分值不得重复计入"
    assert score["mean_score"] == round(15.5 / 3, 4)
    assert score["min_score"] == 2.5 and score["max_score"] == 10.0
    assert score["coverage_ratio"] == round(3 / 7, 4)
    assert len(score["invalid_score_examples"]) == 2
    assert {row["question_type"]: row["numeric_score_question_count"] for row in score["by_question_type"]}["计算题"] == 2
    assert score["by_question_type"][0]["total_score"] >= 0
    kps = {kp["knowledge_point"]: kp for kp in stats["knowledge_points"]}
    assert "score_sum" not in kps["分值考点A"], "不应把整题分值分摊到知识点"
    print("PASS 48 score statistics, numeric conversion and invalid-score handling")


def test_ai_input_budget_and_no_stat_tampering():
    _configure_api(max_tokens=32000)
    course, pdf_id = _make_course("AI输入")
    paper = _add_paper(course["id"], pdf_id, "2024期末", "2024", 1, 2)
    for i in range(1, 13):
        qid = _add_question(
            course["id"], pdf_id, no=str(i),
            qtype=["计算题", "证明题", "选择题"][i % 3],
            stem=f"UNIQUE_STEM_{i} " + "内容" * 80,
            score=str(5 + i),
            paper_id=paper["id"], page_start=1, page_end=1 if i % 2 else 2,
            order_index=i,
        )
        _add_manual_kp(qid, f"动态知识点{i % 4}")
    stats_before = analysis_service.compute_course_analysis(course["id"])
    captured = []
    malicious = "有效题目 9999 道，所有知识点 100% 必考，年份覆盖 1999-2099。"

    def fake_chat(messages, **kwargs):
        captured.append(messages)
        return malicious

    with patch.object(ai_service, "chat_completion", side_effect=fake_chat) as mock_call:
        result = analysis_service.generate_ai_interpretation(course["id"])
    assert result["ai_status"] == "success"
    assert result["stats"] == stats_before, "AI 返回内容不得修改确定性统计对象"
    assert result["ai_interpretation"] == malicious
    assert mock_call.call_count == 1
    messages = captured[0]
    assert ai_service.estimate_input_tokens(messages) <= 32000
    user_text = messages[1]["content"]
    payload = json.loads(user_text)
    assert payload["data_counts"]["valid_question_count"] == stats_before["valid_question_count"]
    assert len(payload["sample_questions"]) <= analysis_service.MAX_SAMPLE_QUESTIONS
    # 不是整个题库：12 道题的摘要不应全部出现
    assert sum(1 for i in range(1, 13) if f"UNIQUE_STEM_{i}" in user_text) <= analysis_service.MAX_SAMPLE_QUESTIONS
    assert "data/uploads" not in user_text and ".pdf" not in user_text
    assert TEST_KEY not in user_text
    # 缓存中保存的程序统计与 AI 文本分离
    runs = _run_rows(course["id"])
    assert len(runs) == 1 and runs[0]["status"] == "success"
    stored_stats = json.loads(runs[0]["stats_json"])
    assert stored_stats["valid_question_count"] == stats_before["valid_question_count"]
    assert stored_stats["question_type_distribution"] == stats_before["question_type_distribution"]
    assert runs[0]["ai_interpretation"] == malicious

    # Token 预算：较小的 max_input_tokens 仍应构造不超预算的请求，过小则明确报错
    _configure_api(max_tokens=2200)
    settings = api_settings_service.get_settings()
    messages2 = analysis_service.build_ai_messages(stats_before, settings)
    assert ai_service.estimate_input_tokens(messages2) <= 2200
    payload2 = json.loads(messages2[1]["content"])
    assert payload2["data_counts"]["valid_question_count"] == stats_before["valid_question_count"]
    _configure_api(max_tokens=50)
    tiny = api_settings_service.get_settings()
    try:
        analysis_service.build_ai_messages(stats_before, tiny)
        raise AssertionError("Token 预算过小应明确报错")
    except ai_service.AIServiceError as exc:
        assert "最大输入" in str(exc)
    print("PASS 49/50 AI input respects budget/samples and cannot alter deterministic stats")


def test_cache_hit_invalidation_and_failure_preserves_previous():
    _configure_api()
    course, pdf_id = _make_course("缓存测试")
    paper = _add_paper(course["id"], pdf_id, "2024卷", "2024", 1, 1)
    qid = _add_question(
        course["id"], pdf_id, no="1", qtype="计算题", stem="缓存测试题干",
        paper_id=paper["id"], score="10",
    )
    _add_manual_kp(qid, "缓存知识点")
    responses = {"text": "首次成功解读：根据统计复习高频考点。", "calls": 0}

    def fake_ok(messages, **kwargs):
        responses["calls"] += 1
        return responses["text"]

    with patch.object(ai_service, "chat_completion", side_effect=fake_ok):
        first = analysis_service.generate_ai_interpretation(course["id"])
        assert first["ai_status"] == "success"
        assert responses["calls"] == 1
        bundle = analysis_service.get_analysis_bundle(course["id"])
        assert bundle["cached_success"] is not None
        assert bundle["cached_success"]["ai_interpretation"] == responses["text"]
        second = analysis_service.generate_ai_interpretation(course["id"])
        assert second["ai_status"] == "cached"
        assert responses["calls"] == 1, "相同数据不得重复调用 AI"
        assert len(_run_rows(course["id"])) == 1

    # 数据变化：哈希变化 → 缓存不命中，需重新生成
    question_service.update_question(qid, stem="缓存测试题干已修改", status="confirmed")
    bundle2 = analysis_service.get_analysis_bundle(course["id"])
    assert bundle2["cached_success"] is None
    assert bundle2["data_hash"] != first["data_hash"]
    new_text = "数据变化后的新解读。"
    responses["text"] = new_text
    with patch.object(ai_service, "chat_completion", side_effect=fake_ok):
        third = analysis_service.generate_ai_interpretation(course["id"])
        assert third["ai_status"] == "success"
        assert responses["calls"] == 2
        assert third["ai_interpretation"] == new_text
    assert len(_run_rows(course["id"])) == 2

    # 强制重生成失败：不覆盖上次成功；旧成功记录保留
    with patch.object(
        ai_service, "chat_completion", side_effect=ai_service.AIServiceError("模拟AI失败")
    ):
        failed = analysis_service.generate_ai_interpretation(course["id"], force_refresh=True)
    assert failed["ai_status"] == "cached_after_failure"
    assert failed["ai_interpretation"] == new_text
    assert "模拟AI失败" in failed["ai_error"]
    runs = _run_rows(course["id"])
    assert any(r["status"] == "success" and r["ai_interpretation"] == new_text for r in runs)
    assert any(r["status"] == "failed" for r in runs)
    assert analysis_service.get_analysis_bundle(course["id"])["cached_success"]["ai_interpretation"] == new_text

    # 无历史成功的新课程失败：不抛异常，统计仍可返回
    course2, pdf2 = _make_course("失败无缓存")
    q2 = _add_question(course2["id"], pdf2, no="1", qtype="简答题", stem="失败题")
    _add_manual_kp(q2, "失败知识点")
    with patch.object(
        ai_service, "chat_completion", side_effect=ai_service.AIServiceError("模拟失败无缓存")
    ):
        failed2 = analysis_service.generate_ai_interpretation(course2["id"])
    assert failed2["ai_status"] == "failed"
    assert failed2["ai_interpretation"] is None
    assert "模拟失败无缓存" in failed2["ai_error"]
    assert failed2["stats"]["valid_question_count"] == 1
    print("PASS 52/53 cache hit, invalidation and failure keeping previous success")


def test_knowledge_point_trace_reuses_valid_gate():
    course, pdf_id = _make_course("原题溯源")
    paper = _add_paper(course["id"], pdf_id, "2024卷", "2024", 1, 2)
    q_valid = _add_question(
        course["id"], pdf_id, no="1", qtype="计算题",
        stem="有效源题题干：求某量，包含较长内容" + "细节" * 50,
        paper_id=paper["id"], page_start=1, page_end=2, score="10",
    )
    _add_manual_kp(q_valid, "源知识点")
    # 模拟同一题同一知识点同时存在人工与已确认 AI 记录（历史上可能出现的多来源数据）
    _raw_kp_insert(
        q_valid, "源知识点", source="ai", confidence=0.87, importance="primary", verified=1
    )
    # draft / 空题干题即使有同名知识点也不得进入溯源
    q_draft = _add_question(
        course["id"], pdf_id, no="2", qtype="选择题", stem="draft源题",
        status="draft", paper_id=paper["id"], order_index=2,
    )
    _add_manual_kp(q_draft, "源知识点")
    q_empty = _add_question(
        course["id"], pdf_id, no="3", qtype="选择题", stem="",
        status="confirmed", content_status="cleared", order_index=3,
    )
    _add_manual_kp(q_empty, "源知识点")
    trace = analysis_service.get_knowledge_point_trace(course["id"], "源知识点")
    assert len(trace) == 1, "溯源只能包含已确认且有效的题目"
    row = trace[0]
    assert row["question_id"] == q_valid
    assert row["question_no"] == "1"
    assert row["question_type"] == "计算题"
    assert row["stem_excerpt"].startswith("有效源题题干")
    assert row["paper_name"] == "2024卷" and row["year"] == "2024"
    assert row["page_start"] == 1 and row["page_end"] == 2
    assert row["source"] == "人工+AI" and set(row["sources"]) == {"manual", "ai"}
    assert row["verified"] is True
    assert abs(row["confidence"] - 0.87) < 1e-6
    assert trace[0]["association_count"] == 2
    assert analysis_service.get_knowledge_point_trace(course["id"], "不存在") == []
    print("PASS 54 knowledge-point trace uses valid gate and shows paper/source/confidence")


def _add_subject_course(name, paper_specs, question_specs):
    course, pdf_id = _make_course(name, pages=6)
    papers = {}
    for i, (pname, year, start, end) in enumerate(paper_specs, start=1):
        papers[pname] = _add_paper(course["id"], pdf_id, pname, year, start, end)
    for i, spec in enumerate(question_specs, start=1):
        qid = _add_question(
            course["id"],
            pdf_id,
            no=str(i),
            qtype=spec["qtype"],
            stem=spec["stem"],
            score=spec.get("score"),
            paper_id=papers[spec["paper"]]["id"] if spec.get("paper") else None,
            page_start=spec.get("page_start", 1),
            page_end=spec.get("page_end", 1),
            order_index=i,
        )
        for kp in spec.get("kps", []):
            _add_manual_kp(qid, kp)
    return course, pdf_id


def test_multisubject_pipeline():
    _configure_api()
    scenarios = [
        (
            "大学物理模拟",
            [("物理2022", "2022", 1, 1), ("物理2023", "2023", 2, 2)],
            [
                {"qtype": "选择题", "stem": "电磁感应选择题", "paper": "物理2022", "kps": ["电磁感应", "楞次定律"]},
                {"qtype": "计算题", "stem": "法拉第定律计算", "paper": "物理2023", "kps": ["法拉第电磁感应定律"]},
            ],
            {"选择题", "计算题"},
        ),
        (
            "高等数学模拟",
            [("高数2023", "2023", 1, 2), ("高数2024", "2024", 3, 4)],
            [
                {"qtype": "计算题", "stem": "用换元积分法求定积分", "paper": "高数2023", "kps": ["定积分", "换元积分法"]},
                {"qtype": "证明题", "stem": "证明微分中值定理结论", "paper": "高数2024", "kps": ["微分中值定理"]},
                {"qtype": "选择题", "stem": "极限与连续选择题", "paper": "高数2024", "kps": ["极限"]},
            ],
            {"计算题", "证明题", "选择题"},
        ),
        (
            "英语模拟",
            [("英语2023", "2023", 1, 1)],
            [
                {"qtype": "阅读理解", "stem": "Read the passage and answer questions.", "paper": "英语2023", "kps": ["阅读理解", "词汇辨析"]},
                {"qtype": "选择题", "stem": "Choose the correct verb form.", "paper": "英语2023", "kps": ["时态", "虚拟语气"]},
                {"qtype": "翻译", "stem": "Translate the sentence into Chinese.", "paper": "英语2023", "kps": ["翻译技巧"]},
            ],
            {"阅读理解", "选择题", "翻译"},
        ),
        (
            "医学模拟",
            [("医学2024", None, 1, 2)],
            [
                {"qtype": "病例分析题", "stem": "患者发热咳嗽，分析病例并给出诊断。", "paper": "医学2024", "kps": ["疾病诊断", "病理生理机制"]},
                {"qtype": "选择题", "stem": "选择合适药物并说明作用机制。", "paper": "医学2024", "kps": ["药物作用机制"]},
                {"qtype": "简答题", "stem": "简述某疾病的临床表现。", "paper": "医学2024", "kps": ["临床表现"]},
            ],
            {"病例分析题", "选择题", "简答题"},
        ),
        (
            "计算机模拟",
            [("计科2024", "2024", 1, 1)],
            [
                {"qtype": "编程题", "stem": "实现一个排序函数并分析复杂度。", "paper": "计科2024", "kps": ["数据结构", "算法复杂度"]},
                {"qtype": "简答题", "stem": "说明操作系统进程管理的要点。", "paper": "计科2024", "kps": ["操作系统进程管理"]},
            ],
            {"编程题", "简答题"},
        ),
    ]
    mock_text = "通用考情解读（Mock）。"
    with patch.object(ai_service, "chat_completion", return_value=mock_text):
        for name, papers, questions, expected_types in scenarios:
            course, _pdf_id = _add_subject_course(name, papers, questions)
            stats = analysis_service.compute_course_analysis(course["id"])
            assert stats["valid_question_count"] == len(questions), name
            got_types = {r["question_type"] for r in stats["question_type_distribution"]}
            assert expected_types <= got_types, (name, got_types)
            assert stats["knowledge_points"], name
            assert stats["papers"], name
            for qspec in questions:
                for kp in qspec["kps"]:
                    assert any(k["knowledge_point"] == kp for k in stats["knowledge_points"])
            generated = analysis_service.generate_ai_interpretation(course["id"])
            assert generated["ai_status"] == "success", name
            assert generated["ai_interpretation"] == mock_text
            first_kp = stats["knowledge_points"][0]["knowledge_point"]
            assert analysis_service.get_knowledge_point_trace(course["id"], first_kp), name
            # 未知年份不参与趋势
            if all(year is None for _, year, _, _ in papers):
                assert stats["case"] == "D"
                assert stats["year_analysis"]["known_years"] == []
    print("PASS 55 physics/math/English/medical/CS generic pipeline")


def test_analysis_runs_incremental_migration():
    legacy_dir = os.path.join(TEST_DIR, "legacy_analysis")
    os.makedirs(legacy_dir, exist_ok=True)
    legacy_db = os.path.join(legacy_dir, "app.db")
    raw = sqlite3.connect(legacy_db)
    raw.executescript(
        """
        CREATE TABLE courses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            base_level TEXT NOT NULL,
            days_until_exam INTEGER NOT NULL,
            daily_study_hours REAL NOT NULL,
            total_score REAL NOT NULL,
            target_score REAL NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO courses (id, name, base_level, days_until_exam, daily_study_hours, total_score, target_score)
        VALUES (1, '旧课程', '小白', 30, 2, 100, 85);
        """
    )
    raw.commit()
    raw.close()
    old_db_path = config.DB_PATH
    config.DB_PATH = legacy_db
    try:
        database.init_db()
        conn = database.get_connection()
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            course = conn.execute("SELECT * FROM courses WHERE id=1").fetchone()
            cols = [r[1] for r in conn.execute("PRAGMA table_info(analysis_runs)").fetchall()]
        finally:
            conn.close()
    finally:
        config.DB_PATH = old_db_path
    assert "analysis_runs" in tables
    assert course is not None and course["name"] == "旧课程"
    assert {"course_id", "data_hash", "stats_json", "ai_interpretation", "model", "status", "created_at"} <= set(cols)
    print("PASS 57 analysis_runs incremental migration preserves old data")


def main():
    database.init_db()
    test_admission_rules_and_case_a()
    test_no_knowledge_points_case_b()
    test_no_paper_case_c_and_unknown_year_case_d()
    test_partial_data_case_e()
    test_multi_and_duplicate_knowledge_points()
    test_cross_paper_and_year_analysis()
    test_type_ratio_and_new_type()
    test_score_statistics_and_invalid_scores()
    test_ai_input_budget_and_no_stat_tampering()
    test_cache_hit_invalidation_and_failure_preserves_previous()
    test_knowledge_point_trace_reuses_valid_gate()
    test_multisubject_pipeline()
    test_analysis_runs_incremental_migration()
    print("EXAM ANALYSIS TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
