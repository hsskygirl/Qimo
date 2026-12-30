# -*- coding: utf-8 -*-
"""
考前速记 · 数据层与系统生成（不调用 AI）。

定位：考前最后 30 分钟冲刺记忆。内容严格按「四个阶段 + 30 分钟记忆量」筛选，
宁可只给少量真正值得记的内容，也不堆砌来不及记的大段教材。

约束：
- 内容严格绑定 course_id，跨课程隔离；
- 系统生成只使用当前课程「已确认且内容有效」的题目与知识点，能可靠提取的才展示，
  无法可靠提取的定义/公式/易错点如实留空并提示，绝不编造、绝不冒充教师考试重点；
- 生成后保存到 SQLite，后续直接读取，绝不每次打开都调用 AI；
- 学习状态（掌握/需要复习）独立持久化，刷新/重进课程后保留。
"""
import hashlib
import json
import re

from database import get_connection

from services import analysis_service, course_service, question_service

# ---- 常量 ----
SOURCE_SYSTEM = "system"
SOURCE_SAMPLE = "sample"
SOURCE_AI = "ai"
SOURCE_LABELS = {
    SOURCE_SYSTEM: "📊 系统推荐（基于课程资料）",
    SOURCE_SAMPLE: "🧪 示例内容（演示）",
    SOURCE_AI: "🤖 AI 生成",
}

KIND_CONCEPT = "concept"
KIND_FORMULA = "formula"
KIND_PITFALL = "pitfall"
KIND_LABELS = {
    KIND_CONCEPT: "知识点",
    KIND_FORMULA: "公式",
    KIND_PITFALL: "易错点",
}

# 重要程度三档：必须掌握 / 重点掌握 / 了解即可
IMPORTANCE_MUST = "must"
IMPORTANCE_KEY = "key"
IMPORTANCE_UNDERSTAND = "understand"
IMPORTANCE_LABELS = {
    IMPORTANCE_MUST: "必须掌握",
    IMPORTANCE_KEY: "重点掌握",
    IMPORTANCE_UNDERSTAND: "了解即可",
}
IMPORTANCE_ORDER = {IMPORTANCE_MUST: 0, IMPORTANCE_KEY: 1, IMPORTANCE_UNDERSTAND: 2}

# 四个阶段（30 分钟冲刺节奏，仅作浏览节奏，不强制等待计时结束）
PHASES = [
    ("concept", "00–05 分钟 · 核心概念"),
    ("formula", "05–15 分钟 · 必记公式"),
    ("pitfall", "15–25 分钟 · 易错点与解题套路"),
    ("quiz", "25–30 分钟 · 快速自测"),
]
PHASE_KEY = {key: label for key, label in PHASES}

# 30 分钟记忆量上限：内容多少服从记忆时间，不为展示完整而塞满
MAX_CONCEPTS = 8
MAX_FORMULAS = 10
MAX_PITFALLS = 10
MAX_CARDS = 15
MAX_QUIZ = 8

STATUS_MASTERED = "mastered"
STATUS_REVIEW = "review"
STATUS_LABELS = {STATUS_MASTERED: "已掌握", STATUS_REVIEW: "需要复习"}

_SYSTEM_NOTE = (
    "本速记由系统根据当前课程「已确认的题目与知识点」自动筛选生成："
    "仅提供考点名称、考频与关联真题证据；未能可靠提取的定义/公式/易错点已如实留空。"
    "重要程度为系统建议，不代表真实考试重点。"
)


def normalize_importance(value) -> str:
    """把任意重要程度表述归一为 must / key / understand。"""
    v = str(value or "").strip().lower()
    if v in ("must", "primary", "main", "core", "必须", "必须掌握", "必考", "主要", "核心", "主"):
        return IMPORTANCE_MUST
    if v in ("key", "secondary", "重点", "重点掌握", "重要", "次要"):
        return IMPORTANCE_KEY
    return IMPORTANCE_UNDERSTAND


# ---- 读取 ----
def get_pack_meta(course_id) -> dict | None:
    """返回当前课程的速记包元信息（无则 None）。"""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM quick_memory_packs WHERE course_id = ?", (course_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _row_to_item(row) -> dict:
    data = dict(row)
    try:
        data["content"] = json.loads(data.get("content_json") or "{}")
    except (TypeError, ValueError):
        data["content"] = {}
    data["importance"] = normalize_importance(data.get("importance"))
    return data


def _row_to_card(row) -> dict:
    return dict(row)


def _row_to_quiz(row) -> dict:
    return dict(row)


def list_items(course_id, *, kind=None, phase=None, chapter=None, search=None) -> list:
    """列出当前课程速记条目，支持按类型 / 阶段 / 章节 / 搜索过滤。"""
    conn = get_connection()
    try:
        sql = "SELECT * FROM quick_memory_items WHERE course_id = ?"
        params = [course_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if phase:
            sql += " AND phase = ?"
            params.append(phase)
        if chapter:
            sql += " AND chapter = ?"
            params.append(chapter)
        if search:
            like = f"%{search}%"
            sql += " AND (search_text LIKE ? OR name LIKE ?)"
            params.extend([like, like])
        sql += " ORDER BY order_index ASC, id ASC"
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_item(r) for r in rows]
    finally:
        conn.close()


def list_cards(course_id, *, chapter=None) -> list:
    conn = get_connection()
    try:
        sql = "SELECT * FROM quick_memory_cards WHERE course_id = ?"
        params = [course_id]
        if chapter:
            sql += " AND chapter = ?"
            params.append(chapter)
        sql += " ORDER BY order_index ASC, id ASC"
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_card(r) for r in rows]
    finally:
        conn.close()


def list_quiz(course_id) -> list:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM quick_memory_quiz WHERE course_id = ? ORDER BY order_index ASC, id ASC",
            (course_id,),
        ).fetchall()
        return [_row_to_quiz(r) for r in rows]
    finally:
        conn.close()


def list_chapters(course_id) -> list:
    """收集当前课程速记中出现的章节名（条目 + 卡片，去重、保持稳定顺序）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT chapter FROM quick_memory_items
            WHERE course_id = ? AND chapter IS NOT NULL AND TRIM(chapter) != ''
            UNION
            SELECT chapter FROM quick_memory_cards
            WHERE course_id = ? AND chapter IS NOT NULL AND TRIM(chapter) != ''
            """,
            (course_id, course_id),
        ).fetchall()
        return [r["chapter"] for r in rows]
    finally:
        conn.close()


# ---- 学习状态 ----
def set_progress(course_id, item_type, item_id, status) -> None:
    """写入某条目的学习状态（mastered / review）。"""
    if status not in (STATUS_MASTERED, STATUS_REVIEW):
        raise ValueError("学习状态无效。")
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO quick_memory_progress (course_id, item_type, item_id, status, updated_at)
            VALUES (?, ?, ?, ?, datetime('now', 'localtime'))
            ON CONFLICT(course_id, item_type, item_id) DO UPDATE SET
                status = excluded.status, updated_at = excluded.updated_at
            """,
            (course_id, item_type, item_id, status),
        )
        conn.commit()
    finally:
        conn.close()


def clear_progress(course_id, item_type, item_id) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "DELETE FROM quick_memory_progress WHERE course_id = ? AND item_type = ? AND item_id = ?",
            (course_id, item_type, item_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_progress_map(course_id) -> dict:
    """返回 {(item_type, item_id): status} 的学习状态映射。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT item_type, item_id, status FROM quick_memory_progress WHERE course_id = ?",
            (course_id,),
        ).fetchall()
        return {(r["item_type"], r["item_id"]): r["status"] for r in rows}
    finally:
        conn.close()


# ---- 写入 ----
def build_search_text(item: dict) -> str:
    """拼出用于搜索/过滤的文本（名称 + 摘要 + 结构化字段正文）。"""
    parts = [str(item.get("name") or ""), str(item.get("summary") or "")]
    content = item.get("content") or {}
    if isinstance(content, dict):
        for val in content.values():
            if isinstance(val, list):
                parts.extend(str(x) for x in val)
            elif val is not None:
                parts.append(str(val))
    elif isinstance(content, str):
        parts.append(content)
    return " ".join(p for p in parts if p)


def signature_of_payload(payload: dict) -> str:
    """计算速记包内容的确定性签名（用于「内容未变化则跳过重复生成」）。"""
    core = {
        "items": [
            {
                "kind": it.get("kind"),
                "name": it.get("name"),
                "summary": it.get("summary"),
                "content": it.get("content"),
                "importance": it.get("importance"),
            }
            for it in (payload.get("items") or [])
        ],
        "cards": [(c.get("front"), c.get("back")) for c in (payload.get("cards") or [])],
        "quiz": [
            (q.get("question"), q.get("answer")) for q in (payload.get("quiz") or [])
        ],
    }
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def save_pack(course_id, payload: dict) -> dict:
    """原子保存/替换当前课程的速记包：单事务内替换条目/卡片/自测，失败整体回滚。"""
    source = payload.get("source") or SOURCE_SYSTEM
    title = payload.get("title") or ""
    note = payload.get("content_note") or ""
    signature = payload.get("data_signature") or signature_of_payload(payload)
    model = payload.get("model")
    items = payload.get("items") or []
    cards = payload.get("cards") or []
    quiz = payload.get("quiz") or []

    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM courses WHERE id = ?", (course_id,)).fetchone() is None:
            raise ValueError("课程不存在或已被删除。")
        conn.execute(
            """
            INSERT INTO quick_memory_packs
                (course_id, source, title, status, data_signature, content_note,
                 item_count, card_count, quiz_count, model, updated_at)
            VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))
            ON CONFLICT(course_id) DO UPDATE SET
                source = excluded.source,
                title = excluded.title,
                status = 'active',
                data_signature = excluded.data_signature,
                content_note = excluded.content_note,
                item_count = excluded.item_count,
                card_count = excluded.card_count,
                quiz_count = excluded.quiz_count,
                model = excluded.model,
                updated_at = excluded.updated_at
            """,
            (course_id, source, title, signature, note, len(items), len(cards), len(quiz), model),
        )
        pack_id = conn.execute(
            "SELECT id FROM quick_memory_packs WHERE course_id = ?", (course_id,)
        ).fetchone()["id"]

        conn.execute("DELETE FROM quick_memory_items WHERE pack_id = ?", (pack_id,))
        conn.execute("DELETE FROM quick_memory_cards WHERE pack_id = ?", (pack_id,))
        conn.execute("DELETE FROM quick_memory_quiz WHERE pack_id = ?", (pack_id,))

        for idx, it in enumerate(items):
            content = it.get("content") or {}
            conn.execute(
                """
                INSERT INTO quick_memory_items
                    (pack_id, course_id, kind, phase, chapter, name, summary,
                     content_json, importance, importance_basis, source, search_text, order_index)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pack_id, course_id,
                    it.get("kind") or KIND_CONCEPT,
                    it.get("phase") or "concept",
                    it.get("chapter") or "",
                    it.get("name") or "",
                    it.get("summary") or "",
                    json.dumps(content, ensure_ascii=False),
                    normalize_importance(it.get("importance")),
                    it.get("importance_basis") or "",
                    source,
                    build_search_text(it),
                    int(it.get("order_index", idx)),
                ),
            )
        for idx, c in enumerate(cards):
            conn.execute(
                """
                INSERT INTO quick_memory_cards
                    (pack_id, course_id, chapter, front, back, source, order_index)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (pack_id, course_id, c.get("chapter") or "", c.get("front") or "",
                 c.get("back") or "", source, int(c.get("order_index", idx))),
            )
        for idx, q in enumerate(quiz):
            conn.execute(
                """
                INSERT INTO quick_memory_quiz
                    (pack_id, course_id, qtype, question, answer, explanation, order_index)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (pack_id, course_id, q.get("qtype") or "简答", q.get("question") or "",
                 q.get("answer") or "", q.get("explanation") or "",
                 int(q.get("order_index", idx))),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_pack_meta(course_id)


def delete_pack(course_id) -> bool:
    conn = get_connection()
    try:
        cur = conn.execute("DELETE FROM quick_memory_packs WHERE course_id = ?", (course_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ---- 系统生成（基于真实课程资料，不调用 AI）----
def _load_questions_kps(course_id):
    """加载当前课程「已确认且内容有效」的题目及其知识点。"""
    pdfs = course_service.list_pdfs(course_id)
    questions = []
    for pdf in pdfs:
        questions.extend(question_service.list_questions_for_analysis(pdf["id"]))
    kps_by_q = {q["id"]: question_service.get_knowledge_points(q["id"]) for q in questions}
    return questions, kps_by_q


def _clean_text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _evidence_for_kp(name, questions, kps_by_q) -> str:
    """取该知识点对应的一道真实题干摘要作为「关联真题」证据。"""
    key = question_service.normalize_knowledge_point_name(name)
    for q in questions:
        keys = {
            question_service.normalize_knowledge_point_name(kp.get("knowledge_point"))
            for kp in kps_by_q.get(q["id"], [])
        }
        stem = _clean_text(q.get("stem"))
        if key in keys and stem:
            return stem[:80] + ("…" if len(stem) > 80 else "")
    return ""


def _importance_from_kp(kp: dict) -> str:
    q_count = int(kp.get("question_count") or 0)
    verified = int(kp.get("verified_association_count") or 0)
    paper_count = int(kp.get("paper_count") or 0)
    if q_count >= 3 or (verified > 0 and q_count >= 2):
        return IMPORTANCE_MUST
    if q_count >= 2 or paper_count >= 2:
        return IMPORTANCE_KEY
    return IMPORTANCE_UNDERSTAND


def _basis_from_kp(kp: dict) -> str:
    parts = [f"题库出现 {int(kp.get('question_count') or 0)} 题"]
    paper_count = int(kp.get("paper_count") or 0)
    if paper_count:
        parts.append(f"覆盖 {paper_count} 套试卷")
    verified = int(kp.get("verified_association_count") or 0)
    parts.append("已人工确认" if verified > 0 else "含未确认 AI 识别")
    parts.append("系统建议，不代表真实考试重点")
    return " · ".join(parts)


def build_system_pack(course_id) -> dict:
    """从真实课程资料确定性生成 30 分钟速记内容（不调用 AI、不伪造）。

    概念：取高频知识点（按覆盖题数排序）作为「核心概念 + 高频考点」；
    公式/易错点：OCR 无法可靠提取，如实留空，交由示例或 AI 生成补充；
    自测：从概念生成「回忆检查」提示。
    """
    stats = analysis_service.compute_course_analysis(course_id)
    course_name = stats.get("course_name") or ""
    kp_stats = stats.get("knowledge_points") or []
    questions, kps_by_q = _load_questions_kps(course_id)

    concepts = []
    for kp in kp_stats[:MAX_CONCEPTS]:
        name = kp.get("knowledge_point") or ""
        if not name:
            continue
        q_count = int(kp.get("question_count") or 0)
        evidence = _evidence_for_kp(name, questions, kps_by_q)
        concepts.append(
            {
                "kind": KIND_CONCEPT,
                "phase": "concept",
                "chapter": "",
                "name": name,
                "summary": f"高频考点：题库出现 {q_count} 题",
                "content": {
                    "definition": "",
                    "explanation": "",
                    "key_points": [],
                    "evidence": evidence,
                },
                "importance": _importance_from_kp(kp),
                "importance_basis": _basis_from_kp(kp),
            }
        )

    quiz = [
        {
            "qtype": "简答",
            "question": f"请回忆「{c['name']}」的核心定义或关键结论。",
            "answer": c["content"].get("evidence") or "（见核心概念卡片）",
            "explanation": "回忆检查：能用自己的话复述即可；记不清就回到「核心概念」阶段再看一遍。",
        }
        for c in concepts[:MAX_QUIZ]
    ]

    note = _SYSTEM_NOTE
    if not kp_stats:
        note = (
            "当前课程没有已保存的知识点，系统无法生成高频考点速记。"
            "请先到「PDF 解析」批量识别并确认知识点，或改用「示例速记 / AI 生成」。"
        )
    elif stats.get("valid_question_count") == 0:
        note = (
            "当前课程没有符合分析条件的有效题目（需已确认、内容有效且题干非空），"
            "系统无法生成速记。请先完成题目确认与复核，或改用「示例速记 / AI 生成」。"
        )

    payload = {
        "source": SOURCE_SYSTEM,
        "title": (f"{course_name} · 考前 30 分钟冲刺" if course_name else "考前 30 分钟冲刺"),
        "content_note": note,
        "items": concepts,
        "cards": [],
        "quiz": quiz,
        "data_signature": signature_of_payload(
            {
                "items": concepts,
                "cards": [],
                "quiz": quiz,
            }
        ),
        "limitations": stats.get("limitations") or [],
    }
    return payload
