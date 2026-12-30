# -*- coding: utf-8 -*-
"""
考前速记服务层测试（独立临时数据库 + Mock AI，不触碰真实 data/app.db）。

覆盖：系统生成（基于真实知识点/考频）、保存与读取、替换不重复、学习状态持久化、
多课程隔离、示例内容、AI 生成编排与 JSON 校验、重要程度归一化、空课程不崩溃。
"""
import json
import os
import shutil
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_quick_memory")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import (  # noqa: E402
    ai_service,
    api_settings_service,
    course_service,
    question_service,
    quick_memory_ai as qma,
    quick_memory_service as qms,
)

assert config.DB_PATH != os.path.join(config.BASE_DIR, "data", "app.db"), "测试不得触碰真实数据库"


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _pdf_bytes():
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _make_course(name):
    course = course_service.create_course(
        name, "小白", 30, 2.0, 100.0, 85.0, [FakePDF(f"{name}.pdf", _pdf_bytes())]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    return course, pdf_id


def _add_question(course_id, pdf_id, *, no, qtype, stem):
    conn = database.get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO questions
                (course_id, pdf_id, paper_name, year, question_no, question_type,
                 stem, options_json, score, page_start, page_end, image_region_json,
                 status, content_status, kp_ai_hash, paper_id, needs_review, order_index)
            VALUES (?, ?, '', '', ?, ?, ?, '[]', NULL, 1, 1, '[]', 'confirmed', 'valid', NULL, NULL, 0, 1)
            """,
            (course_id, pdf_id, no, qtype, stem),
        )
        qid = cur.lastrowid
        conn.commit()
        return qid
    finally:
        conn.close()


def _configure_api():
    api_settings_service.save_settings(
        "https://api.example.com", "sk-quick-memory", "test-model", 64000
    )


def _ai_json():
    return json.dumps(
        {
            "title": "AI 速记",
            "note": "AI 生成，仅供参考",
            "concepts": [
                {
                    "chapter": "第三章", "name": "条件概率", "summary": "一句话",
                    "definition": "P(A|B)=P(AB)/P(B)", "explanation": "缩小样本空间",
                    "key_points": ["P(B)>0"], "importance": "must", "basis": "系统建议",
                }
            ],
            "formulas": [
                {
                    "chapter": "第三章", "name": "条件概率公式",
                    "latex": "P(A|B)=\\frac{P(AB)}{P(B)}", "symbols": "P(A|B) 含义",
                    "condition": "P(B)>0", "scenario": "求条件概率", "pitfall": "分母别写错",
                }
            ],
            "pitfalls": [
                {
                    "chapter": "第三章", "name": "混淆条件概率与联合概率",
                    "category": "概念混淆", "mistake": "写错分母", "correction": "分母是 P(B)",
                }
            ],
            "cards": [{"chapter": "第三章", "front": "什么是条件概率？", "back": "B 发生条件下 A 的概率"}],
            "quiz": [{"qtype": "判断", "question": "P(A|B)=P(AB)/P(B)？", "answer": "正确", "explanation": "定义"}],
        },
        ensure_ascii=False,
    )


def test_build_system_pack():
    database.init_db()
    course, pdf = _make_course("系统生成课程")
    q1 = _add_question(course["id"], pdf, no="1", qtype="计算题", stem="求条件概率 P(A|B)")
    q2 = _add_question(course["id"], pdf, no="2", qtype="计算题", stem="用全概率公式求 P(A)")
    question_service.add_manual_knowledge_point(q1, "条件概率", "primary")
    question_service.add_manual_knowledge_point(q2, "全概率公式", "primary")

    payload = qms.build_system_pack(course["id"])
    assert payload["source"] == qms.SOURCE_SYSTEM
    names = {it["name"] for it in payload["items"]}
    assert "条件概率" in names and "全概率公式" in names
    # 每个概念都带重要程度依据（系统建议）
    assert all(it["importance_basis"] for it in payload["items"])
    # 自测题来自本次速记内容（概念）
    assert payload["quiz"] and all(q["question"] for q in payload["quiz"])
    assert payload["data_signature"]
    print("BUILD SYSTEM PACK OK")


def test_save_read_replace():
    database.init_db()
    course, _ = _make_course("保存替换课程")
    sample = qma.build_sample_pack()
    pack = qms.save_pack(course["id"], sample)
    assert pack["item_count"] == len(sample["items"])
    assert pack["card_count"] == len(sample["cards"])
    assert pack["quiz_count"] == len(sample["quiz"])

    items = qms.list_items(course["id"])
    assert len(items) == len(sample["items"])
    assert len(qms.list_cards(course["id"])) == len(sample["cards"])
    assert len(qms.list_quiz(course["id"])) == len(sample["quiz"])
    # 按类型筛选
    formulas = qms.list_items(course["id"], kind=qms.KIND_FORMULA)
    assert formulas and all(it["kind"] == qms.KIND_FORMULA for it in formulas)

    # 替换：不产生重复，条目数保持一致
    pack2 = qms.save_pack(course["id"], sample)
    assert pack2["item_count"] == pack["item_count"]
    assert len(qms.list_items(course["id"])) == len(sample["items"])
    assert qms.get_pack_meta(course["id"])["id"] == pack["id"]
    print("SAVE READ REPLACE OK")


def test_progress_persistence():
    database.init_db()
    course, _ = _make_course("进度课程")
    qms.save_pack(course["id"], qma.build_sample_pack())
    items = qms.list_items(course["id"])
    it = items[0]
    qms.set_progress(course["id"], "item", it["id"], qms.STATUS_MASTERED)
    qms.set_progress(course["id"], "card", 999, qms.STATUS_REVIEW)
    pmap = qms.get_progress_map(course["id"])
    assert pmap[("item", it["id"])] == qms.STATUS_MASTERED
    assert pmap[("card", 999)] == qms.STATUS_REVIEW
    # 覆盖写
    qms.set_progress(course["id"], "item", it["id"], qms.STATUS_REVIEW)
    assert qms.get_progress_map(course["id"])[("item", it["id"])] == qms.STATUS_REVIEW
    qms.clear_progress(course["id"], "item", it["id"])
    assert ("item", it["id"]) not in qms.get_progress_map(course["id"])
    print("PROGRESS PERSISTENCE OK")


def test_course_isolation():
    database.init_db()
    a, _ = _make_course("隔离A")
    b, _ = _make_course("隔离B")
    qms.save_pack(a["id"], qma.build_sample_pack())
    assert qms.get_pack_meta(a["id"]) is not None
    assert qms.get_pack_meta(b["id"]) is None
    assert qms.list_items(a["id"])
    assert not qms.list_items(b["id"])
    assert not qms.list_cards(b["id"])
    assert not qms.list_quiz(b["id"])
    print("COURSE ISOLATION OK")


def test_sample_pack_marked():
    sample = qma.build_sample_pack()
    assert sample["source"] == qms.SOURCE_SAMPLE
    assert "示例" in sample["content_note"]
    kinds = {it["kind"] for it in sample["items"]}
    assert {qms.KIND_CONCEPT, qms.KIND_FORMULA, qms.KIND_PITFALL} <= kinds
    assert sample["cards"] and sample["quiz"]
    # 公式含 LaTeX
    formulas = [it for it in sample["items"] if it["kind"] == qms.KIND_FORMULA]
    assert formulas and all((f["content"].get("latex") or "").strip() for f in formulas)
    print("SAMPLE PACK OK")


def test_parse_payload():
    valid = qma.parse_payload(_ai_json())
    assert valid["source"] == qms.SOURCE_AI
    kinds = {it["kind"] for it in valid["items"]}
    assert qms.KIND_FORMULA in kinds and qms.KIND_PITFALL in kinds
    assert valid["cards"] and valid["quiz"]

    try:
        qma.parse_payload("这不是 JSON")
        assert False, "坏 JSON 应抛异常"
    except ValueError:
        pass

    try:
        qma.parse_payload('{"concepts": [], "formulas": [], "pitfalls": [], "cards": [], "quiz": []}')
        assert False, "空内容应抛异常"
    except ValueError:
        pass
    print("PARSE PAYLOAD OK")


def test_generate_ai_and_save():
    database.init_db()
    _configure_api()
    course, pdf = _make_course("AI课程")
    _add_question(course["id"], pdf, no="1", qtype="计算题", stem="求条件概率")

    with patch.object(ai_service, "chat_completion", return_value=_ai_json()):
        result = qma.generate_ai_and_save(course["id"])
    assert result["ok"]
    pack = qms.get_pack_meta(course["id"])
    assert pack["source"] == qms.SOURCE_AI
    assert qms.list_items(course["id"]) and qms.list_cards(course["id"]) and qms.list_quiz(course["id"])
    print("GENERATE AI AND SAVE OK")


def test_empty_course_system_pack():
    database.init_db()
    course, _ = _make_course("空课程")
    payload = qms.build_system_pack(course["id"])
    assert payload["source"] == qms.SOURCE_SYSTEM
    assert payload["items"] == [] and payload["quiz"] == []
    assert payload["content_note"]
    print("EMPTY COURSE SYSTEM PACK OK")


def test_normalize_importance():
    assert qms.normalize_importance("must") == qms.IMPORTANCE_MUST
    assert qms.normalize_importance("必须掌握") == qms.IMPORTANCE_MUST
    assert qms.normalize_importance("key") == qms.IMPORTANCE_KEY
    assert qms.normalize_importance("重点掌握") == qms.IMPORTANCE_KEY
    assert qms.normalize_importance("understand") == qms.IMPORTANCE_UNDERSTAND
    assert qms.normalize_importance("随便") == qms.IMPORTANCE_UNDERSTAND
    print("NORMALIZE IMPORTANCE OK")


def main():
    test_build_system_pack()
    test_save_read_replace()
    test_progress_persistence()
    test_course_isolation()
    test_sample_pack_marked()
    test_parse_payload()
    test_generate_ai_and_save()
    test_empty_course_system_pack()
    test_normalize_importance()
    print("QUICK MEMORY SERVICE TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
