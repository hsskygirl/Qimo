# -*- coding: utf-8 -*-
"""
AI 知识点识别、保存、人工管理与 API 成本控制测试。
全部使用独立临时目录与 Mock AI，不调用真实 API，不触碰真实数据库。
"""
import hashlib
import json
import os
import shutil
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_knowledge")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_service,
    api_settings_service,
    course_service,
    knowledge_service,
    pdf_service,
    question_service,
)

TEST_KEY = "sk-knowledge-secret-123456"


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _make_course(name, stems):
    """创建一个单页课程，并按给定题干列表注入 OCR 行拆出等量题目。"""
    course = course_service.create_course(
        name, "小白", 30, 2, 100, 85, [FakePDF(f"{name}.pdf", _make_pdf())]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    page = pdf_service.list_pages(pdf_id)[0]
    rows = ["一、简答题（每题5分）"] + [f"{i}. {s}" for i, s in enumerate(stems, 1)]
    conn = database.get_connection()
    try:
        y = 40
        for i, text in enumerate(rows):
            box = [[60, y], [900, y], [900, y + 28], [60, y + 28]]
            conn.execute(
                "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) "
                "VALUES (?,?,?,?,?)",
                (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
            )
            y += 34
        conn.execute(
            "UPDATE pdf_pages SET ocr_status='done', ocr_text=?, ocr_confidence=0.99, "
            "ocr_engine='test' WHERE id=?",
            ("\n".join(rows), page["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    question_service.split_pdf(pdf_id)
    return course, pdf_id, question_service.list_questions(pdf_id)


def _configure_api(max_tokens=32000):
    api_settings_service.save_settings(
        "https://api.example.com/v1", TEST_KEY, "test-model", max_tokens
    )


def _ai_json(points):
    return json.dumps({"knowledge_points": points}, ensure_ascii=False)


def _confirm(qid, stem=None):
    kwargs = {"status": "confirmed"}
    if stem is not None:
        kwargs["stem"] = stem
    return question_service.update_question(qid, **kwargs)


def _message_text(messages):
    parts = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for p in content:
                if isinstance(p, dict) and p.get("type") == "text":
                    parts.append(p.get("text") or "")
    return "\n".join(parts)


def _source_snapshot(pdf_id):
    rec = pdf_service.get_pdf_record(pdf_id)
    pdf_path = os.path.join(config.UPLOAD_DIR, str(rec["course_id"]), rec["stored_name"])
    with open(pdf_path, "rb") as f:
        pdf_sha = hashlib.sha256(f.read()).hexdigest()
    pages = pdf_service.list_pages(pdf_id)
    lines = []
    page_states = []
    for p in pages:
        page_states.append(
            (p["id"], p["ocr_status"], p["ocr_text"], p["ocr_confidence"], p["image_path"])
        )
        lines.extend(pdf_service.list_page_lines(p["id"]))
    return pdf_sha, page_states, lines


def test_only_confirmed_valid_sent_to_ai():
    _configure_api()
    _course, pdf_id, qs = _make_course(
        "准入过滤",
        [
            "有效已确认题：求函数导数",
            "draft题目：不应发送给AI",
            "待清空题：不应发送给AI",
            "待复核题：不应发送给AI",
        ],
    )
    q0, q1, q2, q3 = qs
    _confirm(q0["id"])
    # q1 保持 draft
    question_service.update_question(q2["id"], status="needs_review")
    question_service.clear_review_questions(pdf_id)  # q2 -> confirmed but cleared/empty
    question_service.update_question(q3["id"], status="needs_review")
    source_before = _source_snapshot(pdf_id)

    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(messages)
        return _ai_json(
            [
                {"knowledge_point": "导数", "importance": "primary", "confidence": 0.95},
                {"knowledge_point": "求导法则", "importance": "secondary", "confidence": 0.8},
                {"knowledge_point": "简答题", "importance": "secondary", "confidence": 0.9},
            ]
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        summary = knowledge_service.identify_pdf_knowledge_points(pdf_id)

    assert summary["eligible"] == 1, summary
    assert summary["success"] == 1, summary
    assert summary["failed"] == 0, summary
    assert summary["skipped"] == 0
    assert summary["excluded"] == 3, summary
    assert len(calls) == 1, "只应请求 1 道有效已确认题"
    sent_text = _message_text(calls[0])
    assert q0["stem"] in sent_text
    for q in (q1, q2, q3):
        assert q["stem"] not in sent_text or not (q["stem"] or "").strip()
    assert "draft题目" not in sent_text
    assert "待清空题" not in sent_text
    assert "待复核题" not in sent_text
    assert TEST_KEY not in sent_text

    saved = question_service.get_knowledge_points(q0["id"])
    names = [k["knowledge_point"] for k in saved]
    assert names == ["导数", "求导法则"], names  # 题型“简答题”应被过滤
    assert all(k["source"] == "ai" for k in saved)
    assert all(k["verified"] is False for k in saved)
    assert saved[0]["importance"] == "primary" and saved[1]["importance"] == "secondary"
    assert abs(saved[0]["confidence"] - 0.95) < 1e-6
    for q in (q1, q2, q3):
        assert question_service.get_knowledge_points(q["id"]) == []
    assert _source_snapshot(pdf_id) == source_before, "原始 PDF/页面/OCR 数据不得改变"
    print("PASS admission filter (draft/cleared/needs_review excluded)")


def test_repeat_skip_force_and_content_change():
    _configure_api()
    _course, pdf_id, qs = _make_course("重复识别", ["题目一去重测试", "题目二去重测试"])
    for q in qs:
        _confirm(q["id"])
    calls = {"n": 0}

    def fake_chat(messages, **kwargs):
        calls["n"] += 1
        return _ai_json(
            [
                {"knowledge_point": "知识点一", "importance": "primary", "confidence": 0.9},
                {"knowledge_point": "知识点二", "importance": "secondary", "confidence": 0.7},
            ]
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        first = knowledge_service.identify_pdf_knowledge_points(pdf_id)
    assert first["success"] == 2 and first["skipped"] == 0, first
    assert calls["n"] == 2
    rows_first = {q["id"]: question_service.get_knowledge_points(q["id"]) for q in qs}
    assert all(len(v) == 2 for v in rows_first.values())

    # 未变化：全部跳过，不再调用 AI
    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        second = knowledge_service.identify_pdf_knowledge_points(pdf_id)
    assert second["skipped"] == 2 and second["success"] == 0 and second["failed"] == 0, second
    assert calls["n"] == 2, "内容未变化时不得重复调用 API"
    assert {q["id"]: question_service.get_knowledge_points(q["id"]) for q in qs} == rows_first

    # force=True：重新识别，但原地更新，不重复插入
    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        third = knowledge_service.identify_pdf_knowledge_points(pdf_id, force=True)
    assert third["success"] == 2 and third["skipped"] == 0, third
    assert calls["n"] == 4
    rows_third = {q["id"]: question_service.get_knowledge_points(q["id"]) for q in qs}
    for qid, rows in rows_third.items():
        assert len(rows) == 2, "强制重识别不得产生重复知识点"
        assert [r["id"] for r in rows] == [r["id"] for r in rows_first[qid]]

    # 题目内容变化：只重识别该题，另一题仍跳过
    _confirm(qs[0]["id"], stem="题目内容已修改：新的去重测试题干")
    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        fourth = knowledge_service.identify_pdf_knowledge_points(pdf_id)
    assert fourth["success"] == 1 and fourth["skipped"] == 1, fourth
    assert calls["n"] == 5, "仅内容变化的题目应重新调用 AI"
    print("PASS repeat skip, force update, content-change re-identify")


def test_ai_manual_isolation():
    _configure_api()
    _course, pdf_id, qs = _make_course("人工隔离", ["人工与AI知识点隔离测试"])
    qid = qs[0]["id"]
    _confirm(qid)

    def fake_initial(messages, **kwargs):
        return _ai_json(
            [
                {"knowledge_point": "AI知识点A", "importance": "primary", "confidence": 0.9},
                {"knowledge_point": "AI知识点B", "importance": "secondary", "confidence": 0.8},
                {"knowledge_point": "AI知识点C", "importance": "secondary", "confidence": 0.7},
            ]
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_initial):
        first = knowledge_service.identify_pdf_knowledge_points(pdf_id)
    assert first["success"] == 1
    rows = {(r["knowledge_point"]): r for r in question_service.get_knowledge_points(qid)}
    assert set(rows) == {"AI知识点A", "AI知识点B", "AI知识点C"}

    manual = question_service.add_manual_knowledge_point(qid, "人工知识点", "primary")
    modified = question_service.update_knowledge_point(
        rows["AI知识点B"]["id"], "人工修改知识点", "primary"
    )
    confirmed_ai = question_service.confirm_knowledge_point(rows["AI知识点A"]["id"])
    assert manual["source"] == "manual" and manual["verified"] is True
    assert modified["source"] == "manual" and modified["verified"] is True
    assert confirmed_ai["source"] == "ai" and confirmed_ai["verified"] is True
    protected_before = {
        r["id"]: r
        for r in question_service.get_knowledge_points(qid)
        if r["source"] == "manual" or r["verified"]
    }
    assert len(protected_before) == 3

    # AI 再次返回不同结果：包含人工同名项与新的 AI 项
    def fake_second(messages, **kwargs):
        return _ai_json(
            [
                {"knowledge_point": "人工知识点", "importance": "secondary", "confidence": 0.9},
                {"knowledge_point": "人工修改知识点", "importance": "secondary", "confidence": 0.9},
                {"knowledge_point": "AI知识点C", "importance": "primary", "confidence": 0.95},
                {"knowledge_point": "AI知识点D", "importance": "secondary", "confidence": 0.75},
            ]
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_second):
        second = knowledge_service.identify_pdf_knowledge_points(pdf_id, force=True)
    assert second["success"] == 1, second
    after = question_service.get_knowledge_points(qid)
    after_by_id = {r["id"]: r for r in after}
    # 人工与已确认 AI 知识点完全保留（包括 id、名称、来源、确认状态）
    for kp_id, old in protected_before.items():
        assert after_by_id[kp_id] == old
    names = [r["knowledge_point"] for r in after]
    for protected_name in ("人工知识点", "人工修改知识点", "AI知识点A"):
        assert names.count(protected_name) == 1, names
    assert "AI知识点D" in names and "AI知识点C" in names
    assert all(
        r["id"] in protected_before
        for r in after
        if r["knowledge_point"] in ("人工知识点", "人工修改知识点", "AI知识点A")
    )
    # 已确认 AI 知识点 A 即使新 AI 结果未列出，也不得被删除
    assert confirmed_ai["id"] in after_by_id

    # AI 返回空列表：人工/已确认仍保留，仅未确认 AI 建议被清理
    with patch.object(ai_service, "chat_completion", return_value=_ai_json([])):
        third = knowledge_service.identify_pdf_knowledge_points(pdf_id, force=True)
    assert third["success"] == 1
    final = question_service.get_knowledge_points(qid)
    final_ids = {r["id"] for r in final}
    for kp_id in protected_before:
        assert kp_id in final_ids, "AI 空结果不得删除人工/已确认知识点"
    assert all(r["source"] == "manual" or r["verified"] for r in final)
    print("PASS AI/manual isolation and protected entries")


def test_manual_knowledge_point_crud():
    _course, _pdf_id, qs = _make_course("人工CRUD", ["人工知识点增删改测试"])
    qid = qs[0]["id"]
    created = question_service.add_manual_knowledge_point(qid, "定积分", "secondary")
    assert created["knowledge_point"] == "定积分"
    assert created["source"] == "manual" and created["verified"] is True
    assert created["confidence"] is None and created["importance"] == "secondary"

    # 同名（含空白）不重复插入，原地更新为人工主要知识点
    promoted = question_service.add_manual_knowledge_point(qid, " 定积分 ", "primary")
    assert promoted["id"] == created["id"]
    assert promoted["importance"] == "primary"
    assert len(question_service.get_knowledge_points(qid)) == 1

    updated = question_service.update_knowledge_point(
        created["id"], "定积分计算", "secondary"
    )
    assert updated["id"] == created["id"]
    assert updated["knowledge_point"] == "定积分计算"
    assert updated["source"] == "manual" and updated["verified"] is True
    assert updated["importance"] == "secondary"

    second = question_service.add_manual_knowledge_point(qid, "换元积分法", "primary")
    assert len(question_service.get_knowledge_points(qid)) == 2
    try:
        question_service.update_knowledge_point(second["id"], "定积分计算", "primary")
        raise AssertionError("修改为同名知识点应报错")
    except ValueError as exc:
        assert "同名" in str(exc)

    assert question_service.delete_knowledge_point(created["id"]) is True
    remaining = question_service.get_knowledge_points(qid)
    assert [r["knowledge_point"] for r in remaining] == ["换元积分法"]
    assert question_service.delete_knowledge_point(999999) is False
    print("PASS manual knowledge point add/update/delete")


def test_api_failure_and_single_question_failure():
    _configure_api()
    _course, pdf_id, qs = _make_course(
        "失败隔离", ["题目一失败保留", "题目二成功继续", "题目三成功继续"]
    )
    for q in qs:
        _confirm(q["id"])

    def fake_ok(messages, **kwargs):
        return _ai_json(
            [{"knowledge_point": "初始知识点", "importance": "primary", "confidence": 0.9}]
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_ok):
        first = knowledge_service.identify_pdf_knowledge_points(pdf_id)
    assert first["success"] == 3
    before = {q["id"]: question_service.get_knowledge_points(q["id"]) for q in qs}
    hashes_before = {q["id"]: question_service.get_question(q["id"])["kp_ai_hash"] for q in qs}

    call_index = {"n": 0}

    def fake_fail_then_ok(messages, **kwargs):
        call_index["n"] += 1
        if call_index["n"] == 1:
            raise ai_service.AIServiceError("模拟接口失败（不包含密钥）")
        return _ai_json(
            [
                {"knowledge_point": "更新知识点", "importance": "primary", "confidence": 0.9},
                {"knowledge_point": "次要知识点", "importance": "secondary", "confidence": 0.8},
            ]
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_fail_then_ok):
        second = knowledge_service.identify_pdf_knowledge_points(pdf_id, force=True)
    assert second["success"] == 2 and second["failed"] == 1, second
    assert second["processed"] == 3
    assert len(second["errors"]) == 1
    assert second["errors"][0]["question_id"] == qs[0]["id"]
    assert "模拟接口失败" in second["errors"][0]["error"]
    assert TEST_KEY not in json.dumps(second, ensure_ascii=False)
    # 单题失败：该题已有知识点与识别哈希保持原样，不丢失
    assert question_service.get_knowledge_points(qs[0]["id"]) == before[qs[0]["id"]]
    assert question_service.get_question(qs[0]["id"])["kp_ai_hash"] == hashes_before[qs[0]["id"]]
    # 其他题继续成功更新
    for q in qs[1:]:
        names = [r["knowledge_point"] for r in question_service.get_knowledge_points(q["id"])]
        assert names == ["更新知识点", "次要知识点"], names
    print("PASS API failure preserves points; single failure does not stop batch")


def test_ai_not_configured_clear_error():
    _course, pdf_id, qs = _make_course("未配置", ["未配置API仍应保留已有知识点"])
    qid = qs[0]["id"]
    _confirm(qid)
    question_service.add_manual_knowledge_point(qid, "原有知识点", "primary")
    before = question_service.get_knowledge_points(qid)
    # 清空 API 设置（仅临时测试库）
    conn = database.get_connection()
    try:
        conn.execute("DELETE FROM api_settings")
        conn.commit()
    finally:
        conn.close()
    with patch.object(ai_service, "chat_completion") as mock_call:
        try:
            knowledge_service.identify_pdf_knowledge_points(pdf_id)
            raise AssertionError("未配置 API 时应报错")
        except ai_service.AIServiceError as exc:
            assert "配置" in str(exc)
            assert TEST_KEY not in str(exc)
        assert mock_call.call_count == 0
    assert question_service.get_knowledge_points(qid) == before
    print("PASS not-configured API clear error and data preservation")


def test_multi_subject_questions_and_no_whole_bank():
    _configure_api()
    stems = [
        "高等数学：求定积分，使用换元积分法计算",
        "大学物理：导体回路磁通量变化产生感应电流并判断方向",
        "医学：高血压患者出现症状，写出诊断和降压药作用机制",
        "英语：Choose the correct verb form for the unreal if-clause",
        "计算机：分析该算法的时间复杂度和操作系统进程管理",
    ]
    _course, pdf_id, qs = _make_course("多学科", stems)
    for q in qs:
        _confirm(q["id"])
    mapping = {
        "定积分": ["定积分", "换元积分法"],
        "磁通量": ["电磁感应", "楞次定律"],
        "高血压": ["疾病诊断", "药物作用机制"],
        "if-clause": ["虚拟语气", "时态"],
        "算法": ["算法复杂度", "数据结构"],
    }
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(messages)
        # 只按用户题目内容路由 Mock 返回；系统提示词中不含具体题目。
        user_text = _message_text([m for m in messages if m.get("role") == "user"])
        for keyword, names in mapping.items():
            if keyword in user_text:
                return _ai_json(
                    [
                        {
                            "knowledge_point": name,
                            "importance": "primary" if i == 0 else "secondary",
                            "confidence": 0.9,
                        }
                        for i, name in enumerate(names)
                    ]
                )
        raise AssertionError("未知题干")

    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        summary = knowledge_service.identify_pdf_knowledge_points(pdf_id)
    assert summary["eligible"] == 5 and summary["success"] == 5, summary
    assert len(calls) == 5, "每道题应独立请求，不能一次发送整份题库"
    for i, q in enumerate(qs):
        sent = _message_text(calls[i])
        assert q["stem"] in sent
        for j, other in enumerate(qs):
            if i != j:
                assert other["stem"] not in sent, "单次请求不得包含其他题目"
        names = [r["knowledge_point"] for r in question_service.get_knowledge_points(q["id"])]
        expected = list(mapping.values())[i]
        assert names == expected, (names, expected)
    print("PASS multi-subject handling and per-question requests")


def test_token_budget_and_image_input():
    _configure_api(max_tokens=900)
    _course, pdf_id, qs = _make_course(
        "预算与图片", ["请根据以下长材料分析其中体现的核心概念：" + ("材料内容" * 400)]
    )
    qid = qs[0]["id"]
    _confirm(qid)
    captured = {}

    def fake_response(status_code=200, payload=None):
        resp = Mock()
        resp.status_code = status_code
        resp.json.return_value = payload or {
            "choices": [
                {"message": {"content": _ai_json(
                    [{"knowledge_point": "核心概念", "importance": "primary", "confidence": 0.9}]
                )}}
            ]
        }
        return resp

    with patch.object(ai_service.requests, "post") as mock_post:
        mock_post.return_value = fake_response()
        summary = knowledge_service.identify_pdf_knowledge_points(pdf_id)
        assert summary["success"] == 1, summary
        payload = mock_post.call_args.kwargs["json"]
        captured["estimate"] = ai_service.estimate_input_tokens(payload["messages"])
        captured["text"] = _message_text(payload["messages"])
        assert captured["estimate"] <= 900, captured["estimate"]
        assert "已截断" in captured["text"]
        assert payload["max_tokens"] == knowledge_service._MAX_OUTPUT_TOKENS
        assert sqlite_has_points(qid)

    # chat_completion 本身也必须在网络请求前拦截超预算输入
    with patch.object(ai_service.requests, "post") as mock_post:
        try:
            ai_service.chat_completion(
                [{"role": "user", "content": "超长内容" * 1000}], max_tokens=10
            )
            raise AssertionError("超过 max_input_tokens 应报错")
        except ai_service.AIServiceError as exc:
            assert "最大输入" in str(exc)
        assert mock_post.call_count == 0

    # 图片输入：需要更大预算；只附带本题目裁剪图，不发送 PDF/页面图路径
    _configure_api(max_tokens=8000)
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(messages)
        return _ai_json(
            [{"knowledge_point": "核心概念", "importance": "primary", "confidence": 0.9}]
        )

    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        with_images = knowledge_service.identify_pdf_knowledge_points(
            pdf_id, include_images=True, force=True
        )
    assert with_images["success"] == 1
    content = calls[-1][1]["content"]
    assert isinstance(content, list)
    image_parts = [p for p in content if p.get("type") == "image_url"]
    assert 1 <= len(image_parts) <= knowledge_service.MAX_IMAGES_PER_QUESTION
    assert image_parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    text = _message_text(calls[-1])
    assert "data/uploads" not in text and ".pdf" not in text

    with patch.object(ai_service, "chat_completion", side_effect=fake_chat):
        without_images = knowledge_service.identify_pdf_knowledge_points(
            pdf_id, include_images=False, force=True
        )
    assert without_images["success"] == 1
    assert isinstance(calls[-1][1]["content"], str)
    print("PASS max_input_tokens budget and optional crop-image input")


def sqlite_has_points(qid):
    return len(question_service.get_knowledge_points(qid)) >= 1


def main():
    database.init_db()
    test_only_confirmed_valid_sent_to_ai()
    test_repeat_skip_force_and_content_change()
    test_ai_manual_isolation()
    test_manual_knowledge_point_crud()
    test_api_failure_and_single_question_failure()
    test_ai_not_configured_clear_error()
    test_multi_subject_questions_and_no_whole_bank()
    test_token_budget_and_image_input()
    print("KNOWLEDGE POINTS TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
