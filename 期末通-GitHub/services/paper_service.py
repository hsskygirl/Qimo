# -*- coding: utf-8 -*-
"""
试卷与年份管理服务。

- 一个 PDF 可以包含多套试卷（exam_papers 表），题目通过 questions.paper_id 关联；
- 不自动猜测旧题年份/归属，未确认归属的题目 paper_id 保持 NULL；
- 按页码范围批量关联题目：题目 [page_start, page_end] 与试卷 [page_start, page_end]
  只要有交集就进入待关联列表；
- 不静默覆盖已归属其他试卷的题目，重叠页码范围必须显式确认；
- 删除试卷前检查关联题目数量，有关联时禁止删除；数据库外键为 ON DELETE SET NULL，
  即使底层直接删除试卷也只会解除关联，不会删除题目。
"""
from database import get_connection
from services import pdf_service, question_service


class PaperError(ValueError):
    """试卷管理业务错误（中文消息，可直接展示给用户）。"""


_UNSET = object()


def _clean_optional_text(value, field, max_length):
    text = "" if value is None else str(value).strip()
    if not text:
        return None
    if len(text) > max_length:
        raise PaperError(f"{field}过长（最多 {max_length} 个字符）。")
    return text


def _clean_required_text(value, field, max_length):
    text = "" if value is None else str(value).strip()
    if not text:
        raise PaperError(f"{field}不能为空。")
    if len(text) > max_length:
        raise PaperError(f"{field}过长（最多 {max_length} 个字符）。")
    return text


def _pdf_page_count(pdf_id) -> int:
    try:
        return int(pdf_service.get_pdf_page_count(pdf_id))
    except Exception:
        raise PaperError("无法读取 PDF 页数，请确认上传的 PDF 文件仍然存在。") from None


def _validate_page_range(page_start, page_end, page_count) -> tuple:
    try:
        start = int(page_start)
        end = int(page_end)
    except (TypeError, ValueError):
        raise PaperError("起始页和结束页必须是整数。") from None
    if isinstance(page_start, bool) or isinstance(page_end, bool):
        raise PaperError("起始页和结束页必须是整数。")
    if start < 1:
        raise PaperError("起始页必须大于等于 1。")
    if end < start:
        raise PaperError("结束页必须大于等于起始页。")
    if page_count and end > page_count:
        raise PaperError(f"结束页不能超过 PDF 总页数（{page_count} 页）。")
    return start, end


def _check_pdf_belongs_to_course(conn, pdf_id, course_id) -> None:
    row = conn.execute(
        "SELECT course_id FROM course_pdfs WHERE id = ?", (pdf_id,)
    ).fetchone()
    if row is None:
        raise PaperError("未找到该 PDF 记录。")
    if int(row["course_id"]) != int(course_id):
        raise PaperError("该 PDF 不属于所选课程，无法创建/管理试卷。")


def get_paper(paper_id):
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT p.*,
                   (SELECT COUNT(*) FROM questions q WHERE q.paper_id = p.id)
                       AS question_count
            FROM exam_papers p
            WHERE p.id = ?
            """,
            (paper_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_papers(pdf_id) -> list:
    """按页码范围、创建顺序列出某 PDF 的全部试卷，并附带关联题目数量。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT p.*,
                   (SELECT COUNT(*) FROM questions q WHERE q.paper_id = p.id)
                       AS question_count
            FROM exam_papers p
            WHERE p.pdf_id = ?
            ORDER BY p.page_start ASC, p.page_end ASC, p.id ASC
            """,
            (pdf_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _ranges_overlap(a_start, a_end, b_start, b_end) -> bool:
    return a_start <= b_end and b_start <= a_end


def list_papers_with_overlap(pdf_id) -> list:
    """列出试卷，并为每套试卷附带与之页码范围重叠的其他试卷摘要。"""
    papers = list_papers(pdf_id)
    for paper in papers:
        paper["overlaps"] = [
            {
                "id": other["id"],
                "name": other["name"],
                "year": other["year"],
                "page_start": other["page_start"],
                "page_end": other["page_end"],
            }
            for other in papers
            if other["id"] != paper["id"]
            and _ranges_overlap(
                paper["page_start"],
                paper["page_end"],
                other["page_start"],
                other["page_end"],
            )
        ]
    return papers


def create_paper(course_id, pdf_id, name, year=None, page_start=None, page_end=None, notes=None) -> dict:
    """创建试卷；年份允许为空，页码必须在 PDF 总页数范围内。"""
    clean_name = _clean_required_text(name, "试卷名称", 200)
    clean_year = _clean_optional_text(year, "年份", 40)
    clean_notes = _clean_optional_text(notes, "备注", 1000)
    page_count = _pdf_page_count(pdf_id)
    start, end = _validate_page_range(page_start, page_end, page_count)

    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _check_pdf_belongs_to_course(conn, pdf_id, course_id)
        cur = conn.execute(
            """
            INSERT INTO exam_papers
                (course_id, pdf_id, name, year, page_start, page_end, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (course_id, pdf_id, clean_name, clean_year, start, end, clean_notes),
        )
        paper_id = cur.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_paper(paper_id)


def update_paper(
    paper_id,
    *,
    name=_UNSET,
    year=_UNSET,
    page_start=_UNSET,
    page_end=_UNSET,
    notes=_UNSET,
) -> dict:
    """编辑试卷信息。修改页码范围不会自动修改已关联题目的归属。"""
    existing = get_paper(paper_id)
    if existing is None:
        raise PaperError("试卷不存在。")

    new_name = (
        existing["name"]
        if name is _UNSET
        else _clean_required_text(name, "试卷名称", 200)
    )
    new_year = (
        existing["year"]
        if year is _UNSET
        else _clean_optional_text(year, "年份", 40)
    )
    new_notes = (
        existing["notes"]
        if notes is _UNSET
        else _clean_optional_text(notes, "备注", 1000)
    )
    raw_start = existing["page_start"] if page_start is _UNSET else page_start
    raw_end = existing["page_end"] if page_end is _UNSET else page_end
    page_count = _pdf_page_count(existing["pdf_id"])
    new_start, new_end = _validate_page_range(raw_start, raw_end, page_count)

    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM exam_papers WHERE id = ?", (paper_id,)
        ).fetchone()
        if row is None:
            raise PaperError("试卷不存在。")
        conn.execute(
            """
            UPDATE exam_papers
            SET name = ?, year = ?, page_start = ?, page_end = ?, notes = ?
            WHERE id = ?
            """,
            (new_name, new_year, new_start, new_end, new_notes, paper_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_paper(paper_id)


def delete_paper(paper_id) -> dict:
    """删除空试卷；仍有关联题目时抛出 PaperError，不删除任何题目。"""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM exam_papers WHERE id = ?", (paper_id,)
        ).fetchone()
        if row is None:
            raise PaperError("试卷不存在。")
        linked = conn.execute(
            "SELECT COUNT(*) AS n FROM questions WHERE paper_id = ?", (paper_id,)
        ).fetchone()["n"]
        if linked > 0:
            raise PaperError(
                f"该试卷仍关联 {linked} 道题目，不能删除。请先解除这些题目的归属或改属其他试卷。"
            )
        conn.execute("DELETE FROM exam_papers WHERE id = ?", (paper_id,))
        conn.commit()
        return {"deleted": 1, "paper_id": paper_id}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def assign_question_paper(question_id, paper_id=None) -> dict:
    """手动设置单道题目的试卷归属；paper_id=None 表示设为未归属。"""
    normalized_paper_id = None
    if paper_id not in (None, ""):
        try:
            normalized_paper_id = int(paper_id)
        except (TypeError, ValueError):
            raise PaperError("试卷 ID 无效。") from None

    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        q = conn.execute(
            "SELECT * FROM questions WHERE id = ?", (question_id,)
        ).fetchone()
        if q is None:
            raise PaperError("题目不存在。")
        if normalized_paper_id is not None:
            paper = conn.execute(
                "SELECT * FROM exam_papers WHERE id = ?", (normalized_paper_id,)
            ).fetchone()
            if paper is None:
                raise PaperError("试卷不存在。")
            if int(paper["pdf_id"]) != int(q["pdf_id"]) or int(paper["course_id"]) != int(q["course_id"]):
                raise PaperError("试卷不属于该题目所在的 PDF/课程，不能关联。")
        conn.execute(
            "UPDATE questions SET paper_id = ? WHERE id = ?",
            (normalized_paper_id, question_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return question_service.get_question(question_id)


def preview_paper_assignment(paper_id) -> dict:
    """查看某试卷页码范围内的待关联题目、冲突与重叠试卷，不修改数据。"""
    paper = get_paper(paper_id)
    if paper is None:
        raise PaperError("试卷不存在。")
    conn = get_connection()
    try:
        questions = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM questions WHERE pdf_id = ? ORDER BY order_index ASC, id ASC",
                (paper["pdf_id"],),
            ).fetchall()
        ]
    finally:
        conn.close()
    papers = list_papers_with_overlap(paper["pdf_id"])
    paper_map = {p["id"]: p for p in papers}
    selected = paper_map.get(paper_id, paper)
    overlapping = selected.get("overlaps", [])
    candidates = []
    counts = {"unassigned": 0, "conflict": 0, "same_paper": 0, "total": 0}
    missing_pages = 0
    for q in questions:
        ps, pe = q.get("page_start"), q.get("page_end")
        if ps is None or pe is None:
            missing_pages += 1
            continue
        if not _ranges_overlap(ps, pe, paper["page_start"], paper["page_end"]):
            continue
        current_id = q.get("paper_id")
        if current_id is None:
            status = "unassigned"
        elif current_id == paper_id:
            status = "same_paper"
        else:
            status = "conflict"
        counts[status] += 1
        counts["total"] += 1
        current_paper = paper_map.get(current_id) if current_id is not None else None
        candidates.append(
            {
                "id": q["id"],
                "question_no": q.get("question_no") or "",
                "question_type": q.get("question_type") or "",
                "page_start": ps,
                "page_end": pe,
                "paper_id": current_id,
                "current_paper_name": current_paper["name"] if current_paper else None,
                "current_paper_year": current_paper["year"] if current_paper else None,
                "status": status,
            }
        )
    return {
        "paper": paper,
        "candidates": candidates,
        "counts": counts,
        "overlapping_papers": overlapping,
        "missing_page_count": missing_pages,
    }


def batch_assign_questions_to_paper(
    paper_id,
    question_ids=None,
    *,
    reassign_conflicts: bool = False,
    confirm_overlap: bool = False,
) -> dict:
    """在单个事务中把页码范围内的题目批量关联到指定试卷。

    - question_ids 为 None 时使用该试卷页码范围内所有题目；
    - reassign_conflicts=False（默认）只关联未归属题目，已归属其他试卷的题目跳过；
    - 只有 reassign_conflicts=True 且用户显式调用时才改属冲突题目；
    - 存在页码范围重叠的其他试卷时，必须 confirm_overlap=True，否则回滚并提示。
    """
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        paper_row = conn.execute(
            "SELECT * FROM exam_papers WHERE id = ?", (paper_id,)
        ).fetchone()
        if paper_row is None:
            raise PaperError("试卷不存在。")
        paper = dict(paper_row)

        overlap_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, name, year, page_start, page_end
                FROM exam_papers
                WHERE pdf_id = ? AND id != ?
                  AND page_start <= ? AND page_end >= ?
                ORDER BY page_start ASC, id ASC
                """,
                (paper["pdf_id"], paper_id, paper["page_end"], paper["page_start"]),
            ).fetchall()
        ]
        if overlap_rows and not confirm_overlap:
            names = "、".join(
                f"《{p['name']}》({p['page_start']}-{p['page_end']}页)" for p in overlap_rows[:3]
            )
            raise PaperError(
                f"该试卷页码范围与以下试卷重叠：{names}。请先确认页码范围重叠再执行批量关联。"
            )

        all_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM questions WHERE pdf_id = ? ORDER BY order_index ASC, id ASC",
                (paper["pdf_id"],),
            ).fetchall()
        ]
        by_id = {q["id"]: q for q in all_rows}

        def _in_range(q):
            ps, pe = q.get("page_start"), q.get("page_end")
            return (
                ps is not None
                and pe is not None
                and _ranges_overlap(ps, pe, paper["page_start"], paper["page_end"])
            )

        if question_ids is None:
            target_questions = [q for q in all_rows if _in_range(q)]
        else:
            target_questions = []
            seen = set()
            for raw_id in question_ids:
                try:
                    qid = int(raw_id)
                except (TypeError, ValueError):
                    raise PaperError("待关联题目 ID 无效。") from None
                if qid in seen:
                    continue
                seen.add(qid)
                q = by_id.get(qid)
                if q is None:
                    raise PaperError(f"题目 {qid} 不属于该 PDF，无法关联。")
                if not _in_range(q):
                    raise PaperError(f"题目 {qid} 不在该试卷页码范围内，无法批量关联。")
                target_questions.append(q)

        result = {
            "assigned": 0,
            "assigned_unassigned": 0,
            "reassigned": 0,
            "skipped_conflicts": 0,
            "skipped_conflict_ids": [],
            "already_in_paper": 0,
            "overlapping_paper_ids": [p["id"] for p in overlap_rows],
        }
        for q in target_questions:
            current = q.get("paper_id")
            if current == paper_id:
                result["already_in_paper"] += 1
                continue
            if current is not None and not reassign_conflicts:
                result["skipped_conflicts"] += 1
                result["skipped_conflict_ids"].append(q["id"])
                continue
            conn.execute(
                "UPDATE questions SET paper_id = ? WHERE id = ?", (paper_id, q["id"])
            )
            result["assigned"] += 1
            if current is None:
                result["assigned_unassigned"] += 1
            else:
                result["reassigned"] += 1
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_questions_for_analysis_with_papers(pdf_id) -> list:
    """在严格复用原分析准入规则的前提下，附带每道题的试卷信息。"""
    questions = question_service.list_questions_for_analysis(pdf_id)
    papers = {p["id"]: p for p in list_papers(pdf_id)}
    result = []
    for q in questions:
        item = dict(q)
        item["paper"] = papers.get(q.get("paper_id"))
        result.append(item)
    return result
