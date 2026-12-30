# -*- coding: utf-8 -*-
"""
试卷与年份管理测试（全部使用独立临时数据库/目录，不触碰真实数据）。
"""
import hashlib
import json
import os
import shutil
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf  # noqa: E402

import config  # noqa: E402

TEST_DIR = os.path.join(config.BASE_DIR, ".test_data_exam_papers")
config.DATA_DIR = TEST_DIR
config.UPLOAD_DIR = os.path.join(TEST_DIR, "uploads")
config.DB_PATH = os.path.join(TEST_DIR, "app.db")
shutil.rmtree(TEST_DIR, ignore_errors=True)

import database  # noqa: E402
from services import course_service, paper_service, pdf_service, question_service  # noqa: E402


class FakePDF:
    def __init__(self, name, data):
        self.name = name
        self._data = data

    def getvalue(self):
        return self._data


def _make_three_page_pdf() -> bytes:
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def _inject(pdf_id, page_no, rows):
    page = next(p for p in pdf_service.list_pages(pdf_id) if p["page_no"] == page_no)
    conn = database.get_connection()
    try:
        conn.execute("DELETE FROM pdf_page_lines WHERE page_id = ?", (page["id"],))
        conn.execute(
            "UPDATE pdf_pages SET ocr_status='done', ocr_text=?, ocr_confidence=0.99, "
            "ocr_engine='test' WHERE id=?",
            ("\n".join(r[0] for r in rows), page["id"]),
        )
        for i, (text, x0, y0, x1, y1) in enumerate(rows):
            box = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            conn.execute(
                "INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json) "
                "VALUES (?,?,?,?,?)",
                (page["id"], i, text, 0.99, json.dumps(box, ensure_ascii=False)),
            )
        conn.commit()
    finally:
        conn.close()


def _make_course_with_questions(name):
    course = course_service.create_course(
        name, "小白", 30, 2, 100, 85, [FakePDF(f"{name}.pdf", _make_three_page_pdf())]
    )
    pdf_id = course_service.list_pdfs(course["id"])[0]["id"]
    pdf_service.ensure_page_images(pdf_id)
    _inject(
        pdf_id,
        1,
        [
            ("一、选择题（每题3分）", 60, 40, 600, 68),
            ("1. 第一题", 60, 80, 600, 108),
            ("A. 甲", 60, 114, 300, 142),
            ("B. 乙", 60, 148, 300, 176),
            ("2. 第二题（跨页）", 60, 210, 600, 238),
        ],
    )
    _inject(
        pdf_id,
        2,
        [
            ("（B）第二题跨页选项", 60, 40, 500, 68),
            ("3. 第三题", 60, 100, 600, 128),
            ("A. 丙", 60, 134, 300, 162),
            ("B. 丁", 60, 168, 300, 196),
            ("4. 第四题", 60, 240, 600, 268),
            ("A. 戊", 60, 274, 300, 302),
            ("B. 己", 60, 308, 300, 336),
        ],
    )
    _inject(
        pdf_id,
        3,
        [
            ("5. 第五题", 60, 40, 600, 68),
            ("A. 庚", 60, 74, 300, 102),
            ("B. 辛", 60, 108, 300, 136),
        ],
    )
    question_service.split_pdf(pdf_id)
    qs = question_service.list_questions(pdf_id)
    assert len(qs) == 5, [(q["question_no"], q["page_start"], q["page_end"]) for q in qs]
    return course, pdf_id, qs


def _q_by_no(qs, no):
    return next(q for q in qs if q["question_no"] == no)


def _file_sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def test_legacy_database_incremental_migration():
    legacy_dir = os.path.join(TEST_DIR, "legacy_db")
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
        CREATE TABLE course_pdfs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            original_name TEXT NOT NULL,
            stored_name TEXT NOT NULL,
            uploaded_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            pdf_id INTEGER NOT NULL,
            paper_name TEXT,
            year TEXT,
            question_no TEXT,
            question_type TEXT,
            stem TEXT,
            options_json TEXT,
            score TEXT,
            page_start INTEGER,
            page_end INTEGER,
            image_region_json TEXT,
            status TEXT NOT NULL DEFAULT 'draft',
            content_status TEXT NOT NULL DEFAULT 'valid',
            kp_ai_hash TEXT,
            needs_review INTEGER NOT NULL DEFAULT 0,
            parent_id INTEGER,
            confidence REAL,
            order_index INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE question_knowledge_points (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id INTEGER NOT NULL,
            knowledge_point TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            confidence REAL,
            importance TEXT NOT NULL DEFAULT 'secondary',
            verified INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO courses (id, name, base_level, days_until_exam, daily_study_hours, total_score, target_score)
        VALUES (1, '旧课程', '小白', 30, 2, 100, 85);
        INSERT INTO course_pdfs (id, course_id, original_name, stored_name)
        VALUES (1, 1, 'old.pdf', 'old.pdf');
        INSERT INTO questions
            (id, course_id, pdf_id, paper_name, year, question_no, question_type, stem,
             options_json, page_start, page_end, status, content_status, needs_review, order_index)
        VALUES
            (5, 1, 1, '旧试卷名', '', '1', '选择题', '旧题一', '[]', 1, 1, 'confirmed', 'valid', 0, 1),
            (9, 1, 1, '旧试卷名', '', '2', '计算题', '旧题二', '[]', 1, 2, 'confirmed', 'valid', 0, 2),
            (12, 1, 1, NULL, '', '3', '未知', '', '[]', 2, 2, 'draft', 'valid', 1, 3);
        INSERT INTO question_knowledge_points
            (question_id, knowledge_point, source, confidence, importance, verified)
        VALUES
            (5, '旧人工知识点', 'manual', NULL, 'primary', 1),
            (9, '旧AI知识点', 'ai', 0.8, 'secondary', 0);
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
            assert "exam_papers" in tables
            q_cols = [r[1] for r in conn.execute("PRAGMA table_info(questions)").fetchall()]
            assert "paper_id" in q_cols
            rows = [dict(r) for r in conn.execute("SELECT * FROM questions ORDER BY id").fetchall()]
            kps = [dict(r) for r in conn.execute("SELECT * FROM question_knowledge_points ORDER BY id").fetchall()]
            fks = [dict(r) for r in conn.execute("PRAGMA foreign_key_list(questions)").fetchall()]
            idxs = [r[1] for r in conn.execute("PRAGMA index_list(questions)").fetchall()]
            paper_count = conn.execute("SELECT COUNT(*) FROM exam_papers").fetchone()[0]
        finally:
            conn.close()
    finally:
        config.DB_PATH = old_db_path

    assert [r["id"] for r in rows] == [5, 9, 12], "旧题目 ID 必须保持不变"
    assert [r["stem"] for r in rows] == ["旧题一", "旧题二", ""]
    assert [r["status"] for r in rows] == ["confirmed", "confirmed", "draft"]
    assert [r["question_type"] for r in rows] == ["选择题", "计算题", "未知"]
    assert [r["year"] for r in rows] == ["", "", ""]
    assert all(r["paper_id"] is None for r in rows), "旧题不得被自动分配试卷"
    assert paper_count == 0, "迁移不得自动创建试卷"
    assert len(kps) == 2
    assert kps[0]["knowledge_point"] == "旧人工知识点" and kps[0]["source"] == "manual"
    assert kps[0]["verified"] == 1 and kps[0]["importance"] == "primary"
    assert kps[1]["knowledge_point"] == "旧AI知识点" and kps[1]["verified"] == 0
    assert kps[1]["confidence"] == 0.8
    assert any(
        fk["from"] == "paper_id"
        and fk["table"] == "exam_papers"
        and fk["on_delete"] == "SET NULL"
        for fk in fks
    )
    assert "idx_questions_paper_id" in idxs
    print("PASS legacy migration preserves questions/knowledge points and leaves paper_id NULL")


def test_multiple_papers_crud_and_validation():
    course, pdf_id, qs = _make_course_with_questions("多试卷CRUD")
    assert paper_service.list_papers(pdf_id) == []
    assert all(q["paper_id"] is None for q in qs)

    p1 = paper_service.create_paper(
        course["id"], pdf_id, "2023年期末", year="2023", page_start=1, page_end=1, notes="第一套"
    )
    p2 = paper_service.create_paper(
        course["id"], pdf_id, "2024年期末", year=None, page_start=2, page_end=2
    )
    p3 = paper_service.create_paper(
        course["id"], pdf_id, "2023年补考", year="2023", page_start=3, page_end=3
    )
    papers = paper_service.list_papers(pdf_id)
    assert len(papers) == 3, "同一 PDF 可以创建多套试卷"
    assert [p["name"] for p in papers] == ["2023年期末", "2024年期末", "2023年补考"]
    assert p2["year"] is None, "年份必须允许为空"
    assert all(p["question_count"] == 0 for p in papers)
    assert all(q["paper_id"] is None for q in question_service.list_questions(pdf_id))

    # 校验失败不得写入
    for kwargs in [
        dict(name="", year="2024", page_start=1, page_end=1),
        dict(name="倒置页码", year="2024", page_start=3, page_end=2),
        dict(name="越界", year="2024", page_start=1, page_end=4),
        dict(name="起始0", year="2024", page_start=0, page_end=1),
    ]:
        try:
            paper_service.create_paper(course["id"], pdf_id, **kwargs)
            raise AssertionError(f"非法试卷应校验失败：{kwargs}")
        except paper_service.PaperError:
            pass
    assert len(paper_service.list_papers(pdf_id)) == 3

    updated = paper_service.update_paper(
        p1["id"], name="2023年期末（A卷）", year="2023-2024", notes="修改备注"
    )
    assert updated["name"] == "2023年期末（A卷）"
    assert updated["year"] == "2023-2024"
    assert updated["notes"] == "修改备注"
    assert updated["page_start"] == 1 and updated["page_end"] == 1
    cleared_year = paper_service.update_paper(p1["id"], year="")
    assert cleared_year["year"] is None, "年份可被清空"
    repaged = paper_service.update_paper(p1["id"], page_start=1, page_end=2)
    assert repaged["page_start"] == 1 and repaged["page_end"] == 2
    # 修改页码范围不会自动修改题目归属或题目本身
    assert all(q["paper_id"] is None for q in question_service.list_questions(pdf_id))

    # 课程/试卷不匹配
    other_course, other_pdf_id, _ = _make_course_with_questions("其他课程")
    try:
        paper_service.create_paper(
            other_course["id"], pdf_id, "错误归属", year=None, page_start=1, page_end=1
        )
        raise AssertionError("PDF 与课程不匹配应失败")
    except paper_service.PaperError:
        pass
    print("PASS multiple papers CRUD and validation")


def test_batch_assignment_cross_page_conflicts_and_overlap():
    course, pdf_id, qs = _make_course_with_questions("批量关联")
    q1, q2, q3, q4, q5 = qs
    # 前置：确认跨页题页码
    assert (q1["page_start"], q1["page_end"]) == (1, 1)
    assert (q2["page_start"], q2["page_end"]) == (1, 2), "第二题应跨第1-2页"
    assert (q3["page_start"], q3["page_end"]) == (2, 2)
    assert (q4["page_start"], q4["page_end"]) == (2, 2)
    assert (q5["page_start"], q5["page_end"]) == (3, 3)

    p1 = paper_service.create_paper(
        course["id"], pdf_id, "第1页卷", year="2023", page_start=1, page_end=1
    )
    preview = paper_service.preview_paper_assignment(p1["id"])
    ids = [c["id"] for c in preview["candidates"]]
    assert set(ids) == {q1["id"], q2["id"]}, ids
    assert preview["counts"] == {"unassigned": 2, "conflict": 0, "same_paper": 0, "total": 2}
    assert preview["overlapping_papers"] == []

    result = paper_service.batch_assign_questions_to_paper(p1["id"])
    assert result["assigned"] == 2 and result["assigned_unassigned"] == 2
    assert result["reassigned"] == 0 and result["skipped_conflicts"] == 0
    assert question_service.get_question(q1["id"])["paper_id"] == p1["id"]
    assert question_service.get_question(q2["id"])["paper_id"] == p1["id"], "跨页题应按交集列入并关联"
    assert question_service.get_question(q3["id"])["paper_id"] is None
    assert question_service.get_question(q4["id"])["paper_id"] is None
    assert question_service.get_question(q5["id"])["paper_id"] is None

    p2 = paper_service.create_paper(
        course["id"], pdf_id, "第2页卷", year="2024", page_start=2, page_end=2
    )
    preview2 = paper_service.preview_paper_assignment(p2["id"])
    status = {c["id"]: c["status"] for c in preview2["candidates"]}
    assert status == {
        q2["id"]: "conflict",
        q3["id"]: "unassigned",
        q4["id"]: "unassigned",
    }, status
    assert preview2["counts"]["unassigned"] == 2 and preview2["counts"]["conflict"] == 1

    # 默认不覆盖冲突题：只关联未归属的 q3/q4，跳过 q2
    res2 = paper_service.batch_assign_questions_to_paper(p2["id"])
    assert res2["assigned"] == 2 and res2["assigned_unassigned"] == 2
    assert res2["skipped_conflicts"] == 1 and res2["skipped_conflict_ids"] == [q2["id"]]
    assert question_service.get_question(q2["id"])["paper_id"] == p1["id"], "不得静默覆盖已归属其他试卷的题"
    assert question_service.get_question(q3["id"])["paper_id"] == p2["id"]
    assert question_service.get_question(q4["id"])["paper_id"] == p2["id"]

    # 显式允许后才改属冲突题
    res3 = paper_service.batch_assign_questions_to_paper(
        p2["id"], [q2["id"]], reassign_conflicts=True
    )
    assert res3["assigned"] == 1 and res3["reassigned"] == 1
    assert question_service.get_question(q2["id"])["paper_id"] == p2["id"]

    # 重叠页码范围：创建/预览提示，批量关联未确认则报错且不改数据
    p3 = paper_service.create_paper(
        course["id"], pdf_id, "第2-3页卷", year=None, page_start=2, page_end=3
    )
    papers_overlap = paper_service.list_papers_with_overlap(pdf_id)
    p3_view = next(p for p in papers_overlap if p["id"] == p3["id"])
    assert [o["id"] for o in p3_view["overlaps"]] == [p2["id"]]
    preview3 = paper_service.preview_paper_assignment(p3["id"])
    assert [o["id"] for o in preview3["overlapping_papers"]] == [p2["id"]]
    assert {c["id"]: c["status"] for c in preview3["candidates"]} == {
        q2["id"]: "conflict",
        q3["id"]: "conflict",
        q4["id"]: "conflict",
        q5["id"]: "unassigned",
    }
    before = {
        qid: question_service.get_question(qid)["paper_id"]
        for qid in (q2["id"], q3["id"], q4["id"], q5["id"])
    }
    try:
        paper_service.batch_assign_questions_to_paper(p3["id"])
        raise AssertionError("页码范围重叠且未确认时应拒绝批量关联")
    except paper_service.PaperError as exc:
        assert "重叠" in str(exc)
    assert {
        qid: question_service.get_question(qid)["paper_id"]
        for qid in before
    } == before, "拒绝后题目归属应完全不变"

    # 确认重叠后，默认仍不覆盖冲突；只关联未归属 q5
    res4 = paper_service.batch_assign_questions_to_paper(
        p3["id"], confirm_overlap=True
    )
    assert res4["assigned"] == 1 and res4["assigned_unassigned"] == 1
    assert res4["skipped_conflicts"] == 3
    assert question_service.get_question(q5["id"])["paper_id"] == p3["id"]
    assert question_service.get_question(q3["id"])["paper_id"] == p2["id"]
    # 重叠 + 显式改属确认，才迁移冲突题
    res5 = paper_service.batch_assign_questions_to_paper(
        p3["id"],
        [q2["id"], q3["id"], q4["id"], q5["id"]],
        reassign_conflicts=True,
        confirm_overlap=True,
    )
    assert res5["assigned"] == 3 and res5["reassigned"] == 3
    assert res5["already_in_paper"] == 1
    for q in (q2, q3, q4, q5):
        assert question_service.get_question(q["id"])["paper_id"] == p3["id"]
    assert question_service.get_question(q1["id"])["paper_id"] == p1["id"]
    print("PASS batch range assignment, cross-page, conflicts, and overlap safety")


def test_batch_transaction_rollback():
    course, pdf_id, qs = _make_course_with_questions("批量回滚")
    q1, q2 = qs[0], qs[1]
    paper = paper_service.create_paper(
        course["id"], pdf_id, "回滚测试卷", year=None, page_start=1, page_end=1
    )
    # 用临时 SQLite 触发器模拟第二题更新失败：第一题已 UPDATE 后触发异常，验证整体回滚
    conn = database.get_connection()
    try:
        conn.execute(
            f"""
            CREATE TRIGGER fail_second_assignment
            BEFORE UPDATE OF paper_id ON questions
            WHEN NEW.paper_id = {int(paper['id'])} AND OLD.id = {int(q2['id'])}
            BEGIN
                SELECT RAISE(ABORT, '模拟批量关联失败');
            END;
            """
        )
        conn.commit()
    finally:
        conn.close()
    try:
        paper_service.batch_assign_questions_to_paper(
            paper["id"], [q1["id"], q2["id"]]
        )
        raise AssertionError("触发器模拟失败时应抛异常")
    except Exception as exc:
        assert "模拟批量关联失败" in str(exc)
    assert question_service.get_question(q1["id"])["paper_id"] is None, "第一题更新必须回滚"
    assert question_service.get_question(q2["id"])["paper_id"] is None
    assert paper_service.get_paper(paper["id"])["question_count"] == 0
    conn = database.get_connection()
    try:
        conn.execute("DROP TRIGGER fail_second_assignment")
        conn.commit()
    finally:
        conn.close()
    print("PASS batch assignment full rollback on failure")


def test_manual_assignment_unassign_and_delete_protection():
    course, pdf_id, qs = _make_course_with_questions("手工归属")
    q1, q2, q3 = qs[0], qs[1], qs[2]
    empty_paper = paper_service.create_paper(
        course["id"], pdf_id, "空试卷", year=None, page_start=3, page_end=3
    )
    p1 = paper_service.create_paper(
        course["id"], pdf_id, "手工归属卷", year="2022", page_start=1, page_end=1
    )

    assigned = paper_service.assign_question_paper(q1["id"], p1["id"])
    assert assigned["paper_id"] == p1["id"]
    unassigned = paper_service.assign_question_paper(q1["id"], None)
    assert unassigned["paper_id"] is None
    # 解除关联后删除空试卷
    paper_service.delete_paper(empty_paper["id"])
    assert paper_service.get_paper(empty_paper["id"]) is None
    assert question_service.get_question(q1["id"]) is not None

    # 有题目的试卷禁止删除
    paper_service.assign_question_paper(q2["id"], p1["id"])
    paper_service.assign_question_paper(q3["id"], p1["id"])
    try:
        paper_service.delete_paper(p1["id"])
        raise AssertionError("仍有关联题目的试卷不应被删除")
    except paper_service.PaperError as exc:
        assert "2" in str(exc) and "不能删除" in str(exc)
    assert paper_service.get_paper(p1["id"]) is not None
    assert question_service.get_question(q2["id"])["paper_id"] == p1["id"]
    assert question_service.get_question(q3["id"])["paper_id"] == p1["id"]
    paper_service.assign_question_paper(q2["id"], None)
    paper_service.assign_question_paper(q3["id"], None)
    paper_service.delete_paper(p1["id"])
    assert paper_service.get_paper(p1["id"]) is None
    assert len(question_service.list_questions(pdf_id)) == 5, "删除试卷不得删除题目"

    # 跨 PDF/课程不能关联
    other_course, other_pdf_id, other_qs = _make_course_with_questions("另一门课")
    other_paper = paper_service.create_paper(
        other_course["id"], other_pdf_id, "他卷", year=None, page_start=1, page_end=1
    )
    try:
        paper_service.assign_question_paper(q1["id"], other_paper["id"])
        raise AssertionError("不能把题目关联到其他 PDF 的试卷")
    except paper_service.PaperError:
        pass

    # 数据库层：即使绕过服务直接删除试卷，也只是解除题目关联（SET NULL），不删除题目
    p_db = paper_service.create_paper(
        course["id"], pdf_id, "DB外键保护卷", year=None, page_start=1, page_end=1
    )
    paper_service.assign_question_paper(q1["id"], p_db["id"])
    conn = database.get_connection()
    try:
        conn.execute("DELETE FROM exam_papers WHERE id = ?", (p_db["id"],))
        conn.commit()
    finally:
        conn.close()
    q_after = question_service.get_question(q1["id"])
    assert q_after is not None and q_after["paper_id"] is None, "试卷删除后题目必须保留并解除关联"

    # 课程删除：关联试卷与题目按既有级联规则正常清理，不产生外键冲突
    paper_service.assign_question_paper(other_qs[0]["id"], other_paper["id"])
    course_service.delete_course(other_course["id"])
    assert paper_service.get_paper(other_paper["id"]) is None
    assert question_service.get_question(other_qs[0]["id"]) is None
    print("PASS manual assignment/unassign and delete protection")


def test_analysis_entry_reads_paper_without_relaxing_gate():
    course, pdf_id, qs = _make_course_with_questions("分析入口")
    q1, q2, q3, q4, q5 = qs
    # 只确认 q1，其他保持 draft
    question_service.update_question(q1["id"], status="confirmed")
    paper = paper_service.create_paper(
        course["id"], pdf_id, "2023期末", year="2023", page_start=1, page_end=2, notes="含跨页题"
    )
    paper_service.batch_assign_questions_to_paper(paper["id"])
    # q2 跨页、q3/q4 第2页均为 draft，不得进入分析入口
    assert {q["id"] for q in question_service.list_questions(pdf_id) if q["paper_id"] == paper["id"]} == {
        q1["id"], q2["id"], q3["id"], q4["id"]
    }
    base = question_service.list_questions_for_analysis(pdf_id)
    enriched = paper_service.list_questions_for_analysis_with_papers(pdf_id)
    assert [q["id"] for q in base] == [q1["id"]], "分析准入规则不得放宽"
    assert [q["id"] for q in enriched] == [q1["id"]]
    assert base[0]["paper_id"] == paper["id"], "原分析入口题目记录应能读取 paper_id"
    assert enriched[0]["paper"]["id"] == paper["id"]
    assert enriched[0]["paper"]["name"] == "2023期末"
    assert enriched[0]["paper"]["year"] == "2023"
    assert enriched[0]["paper"]["page_start"] == 1 and enriched[0]["paper"]["page_end"] == 2
    print("PASS analysis entry reads paper info without relaxing admission rules")


def test_pdf_and_ocr_unchanged_by_paper_management():
    course, pdf_id, qs = _make_course_with_questions("原数据不变")
    rec = pdf_service.get_pdf_record(pdf_id)
    pdf_path = os.path.join(config.UPLOAD_DIR, str(course["id"]), rec["stored_name"])
    pdf_sha = _file_sha(pdf_path)
    page_states = [
        (p["id"], p["page_no"], p["image_path"], p["ocr_status"], p["ocr_text"])
        for p in pdf_service.list_pages(pdf_id)
    ]
    lines = []
    for p in pdf_service.list_pages(pdf_id):
        lines.extend(pdf_service.list_page_lines(p["id"]))
    q_snapshot = [
        (q["id"], q["stem"], q["status"], q["question_type"], q["page_start"], q["page_end"])
        for q in question_service.list_questions(pdf_id)
    ]

    p1 = paper_service.create_paper(
        course["id"], pdf_id, "2023期末", year="2023", page_start=1, page_end=1
    )
    paper_service.update_paper(p1["id"], name="2023期末A", year="2023", notes="备注")
    preview = paper_service.preview_paper_assignment(p1["id"])
    paper_service.batch_assign_questions_to_paper(p1["id"])
    paper_service.assign_question_paper(qs[4]["id"], None)

    assert _file_sha(pdf_path) == pdf_sha
    assert [
        (p["id"], p["page_no"], p["image_path"], p["ocr_status"], p["ocr_text"])
        for p in pdf_service.list_pages(pdf_id)
    ] == page_states
    lines_after = []
    for p in pdf_service.list_pages(pdf_id):
        lines_after.extend(pdf_service.list_page_lines(p["id"]))
    assert lines_after == lines
    assert [
        (q["id"], q["stem"], q["status"], q["question_type"], q["page_start"], q["page_end"])
        for q in question_service.list_questions(pdf_id)
    ] == q_snapshot
    assert len(question_service.list_questions(pdf_id)) == 5
    print("PASS original PDF/OCR/questions unchanged by paper management")


def main():
    database.init_db()
    test_legacy_database_incremental_migration()
    test_multiple_papers_crud_and_validation()
    test_batch_assignment_cross_page_conflicts_and_overlap()
    test_batch_transaction_rollback()
    test_manual_assignment_unassign_and_delete_protection()
    test_analysis_entry_reads_paper_without_relaxing_gate()
    test_pdf_and_ocr_unchanged_by_paper_management()
    print("EXAM PAPERS TEST OK")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TEST_DIR, ignore_errors=True)
