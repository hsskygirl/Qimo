# -*- coding: utf-8 -*-
"""
AI 教学模块 · 对话上下文管理（历史对话与学习记录）。

职责：
- 会话（session）与消息（message）的 SQLite 持久化，严格绑定课程并做归属校验；
- 保留最近若干轮对话；组装给 AI 的历史上下文（含长度控制与轻量摘要）；
- 支持开启新对话、删除会话、查看历史学习记录；不同课程之间完全隔离。

关于「超出上下文预算后的历史摘要」：当前阶段尚未接入真实 AI 做摘要，因此采用
「确定性截断 + 摘要占位」策略——保留最近 N 轮、每轮压缩为短摘要文本；未来接入真实
API 后，可在此处把超限的旧历史替换为调用模型的摘要结果，接口无需改动。
"""
import json

from database import get_connection

# 运行模式
MODE_MOCK = "mock"
MODE_REAL = "real"

# 历史上下文预算
HISTORY_TURNS = 10           # 最多保留的最近对话轮数（每轮 = 用户 + 助教）
HISTORY_PER_TURN_CHARS = 700  # 每轮压缩后的字符上限


def _now():
    return None  # 由 SQLite 默认值 datetime('now','localtime') 生成


def create_session(course_id: int, title: str, mode: str = MODE_MOCK) -> dict:
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO ai_teaching_sessions (course_id, title, mode) VALUES (?, ?, ?)",
            (int(course_id), (title or "未命名对话").strip(), mode or MODE_MOCK),
        )
        conn.commit()
        sid = cur.lastrowid
    finally:
        conn.close()
    return get_session(sid, course_id)


def get_session(session_id, course_id=None) -> dict | None:
    conn = get_connection()
    try:
        if course_id is not None:
            row = conn.execute(
                "SELECT * FROM ai_teaching_sessions WHERE id = ? AND course_id = ?",
                (session_id, int(course_id)),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM ai_teaching_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_sessions(course_id: int) -> list:
    """返回某课程的全部会话（含消息数与最近活动时间，按最近活动倒序）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM ai_teaching_messages m WHERE m.session_id = s.id) AS message_count,
                   (SELECT MAX(m.created_at) FROM ai_teaching_messages m WHERE m.session_id = s.id) AS last_activity
            FROM ai_teaching_sessions s
            WHERE s.course_id = ?
            ORDER BY COALESCE(last_activity, s.created_at) DESC, s.id DESC
            """,
            (int(course_id),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def rename_session(session_id, course_id, title) -> dict | None:
    session = get_session(session_id, course_id)
    if session is None:
        raise ValueError("会话不存在或不属于当前课程。")
    clean = (title or "").strip()
    if not clean:
        raise ValueError("会话标题不能为空。")
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE ai_teaching_sessions SET title = ?, updated_at = datetime('now','localtime') WHERE id = ?",
            (clean, session_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_session(session_id, course_id)


def delete_session(session_id, course_id) -> bool:
    session = get_session(session_id, course_id)
    if session is None:
        return False
    conn = get_connection()
    try:
        cur = conn.execute(
            "DELETE FROM ai_teaching_sessions WHERE id = ? AND course_id = ?",
            (session_id, int(course_id)),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def append_message(
    session_id,
    course_id,
    *,
    role,
    task_type=None,
    user_input=None,
    content=None,
    raw_text=None,
    status="success",
    error_message=None,
    mode=MODE_MOCK,
) -> dict:
    """追加一条消息（user 或 assistant），并更新会话活动时间。"""
    session = get_session(session_id, course_id)
    if session is None:
        raise ValueError("会话不存在或不属于当前课程。")
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO ai_teaching_messages
                (session_id, role, task_type, user_input_json, content_json,
                 raw_text, status, error_message, mode)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(session_id),
                role,
                task_type,
                json.dumps(user_input, ensure_ascii=False) if user_input is not None else None,
                json.dumps(content, ensure_ascii=False) if content is not None else None,
                raw_text,
                status,
                error_message,
                mode or MODE_MOCK,
            ),
        )
        conn.execute(
            "UPDATE ai_teaching_sessions SET updated_at = datetime('now','localtime') WHERE id = ?",
            (int(session_id),),
        )
        conn.commit()
        mid = cur.lastrowid
    finally:
        conn.close()
    return get_message(mid, course_id)


def get_message(message_id, course_id=None) -> dict | None:
    conn = get_connection()
    try:
        if course_id is not None:
            row = conn.execute(
                """
                SELECT m.* FROM ai_teaching_messages m
                JOIN ai_teaching_sessions s ON s.id = m.session_id
                WHERE m.id = ? AND s.course_id = ?
                """,
                (message_id, int(course_id)),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM ai_teaching_messages WHERE id = ?", (message_id,)
            ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_messages(session_id, course_id=None) -> list:
    """返回某会话的全部消息（按时间正序）。"""
    session = get_session(session_id, course_id)
    if session is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM ai_teaching_messages WHERE session_id = ? ORDER BY id ASC",
            (int(session_id),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 历史上下文组装（供 AI 调用）
# ---------------------------------------------------------------------------
def _parse_json(value):
    if not value:
        return None
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return None


def default_title(variables: dict, task_meta=None) -> str:
    """根据用户输入生成会话标题（优先主题，其次问题，最后任务名）。"""
    variables = variables or {}
    topic = str(variables.get("topic") or "").strip()
    if topic:
        return topic[:24]
    question = str(variables.get("user_question") or "").strip()
    if question:
        return question[:24]
    label = (task_meta or {}).get("label") or "教学对话"
    return label


def _compact_user(msg: dict) -> str:
    ui = _parse_json(msg.get("user_input_json")) or {}
    parts = []
    task = str(ui.get("task_label") or ui.get("task_type") or "")
    if task:
        parts.append(f"任务:{task}")
    topic = str(ui.get("topic") or "").strip()
    if topic:
        parts.append(f"主题:{topic}")
    question = str(ui.get("user_question") or "").strip()
    if question:
        parts.append(f"问题:{question}")
    problem = str(ui.get("problem_content") or "").strip()
    if problem:
        parts.append(f"题目:{problem}")
    return "；".join(parts) or "（无内容）"


def _compact_assistant(msg: dict) -> str:
    content = _parse_json(msg.get("content_json"))
    if not isinstance(content, dict):
        raw = str(msg.get("raw_text") or "")
        return raw if raw else "（空回复）"
    topic = str(content.get("topic") or "").strip()
    c = content.get("content")
    if not isinstance(c, dict):
        c = {}
    pieces = []
    for key in (
        "title",
        "formula_name",
        "core_concept",
        "approach",
        "answer",
        "summary",
        "correct_answer",
    ):
        v = str(c.get(key) or "").strip()
        if v and v not in pieces:
            pieces.append(v)
    digest = "；".join(pieces)
    if topic and topic not in digest:
        digest = f"主题:{topic}；" + digest
    return digest or str(msg.get("raw_text") or "")[:200]


def build_history(session_id, course_id=None, *, turns=HISTORY_TURNS, max_chars=HISTORY_PER_TURN_CHARS) -> list:
    """组装最近若干轮对话为 AI 可用的 history（每轮压缩为短文本并截断）。

    返回 [{"role":"user","content":...}, {"role":"assistant","content":...}, ...]。
    """
    messages = list_messages(session_id, course_id)
    history = []
    for msg in messages:
        if msg.get("role") == "user":
            history.append({"role": "user", "content": _compact_user(msg)[:max_chars]})
        elif msg.get("role") == "assistant":
            # 仅保留成功或回退的助教回复作为上下文，错误信息不参与
            if msg.get("status") in ("success", "fallback"):
                history.append({"role": "assistant", "content": _compact_assistant(msg)[:max_chars]})
    # 保留最近 turns 轮（每轮 = user + assistant，从后往前取整组）
    if turns > 0 and len(history) > turns * 2:
        history = history[-(turns * 2):]
    return history


def history_note(session_id, course_id=None, *, turns=HISTORY_TURNS) -> str | None:
    """当历史超过上下文预算时，返回一段「已截断/摘要」说明；否则返回 None。"""
    messages = list_messages(session_id, course_id)
    user_turns = sum(1 for m in messages if m.get("role") == "user")
    if user_turns > turns:
        return f"历史对话超过 {turns} 轮，已仅保留最近 {turns} 轮并做压缩；更早内容未纳入本次上下文。"
    return None
