# -*- coding: utf-8 -*-
"""
复习计划数据层（第四模块）。

职责：
- 计划 / 版本 / 任务的增删改查，全部严格绑定 course_id；
- 计划状态计算（未开始/进行中/已完成/已过期）；
- 版本管理：生成版本（草稿）→ 用户确认后激活；当前版本必须属于当前计划；
- 任务的计划/版本一致性校验、完成状态独立持久化；
- AI 原始建议（ai_snapshot）与当前内容分离；手动任务无 AI 快照。

约束：
- 所有查询/写入都校验课程归属，不信任前端传入的 ID；
- 创建版本 + 保存任务、激活版本分别在事务内完成，失败不留半成品。
"""
import json
from datetime import date, datetime

from database import get_connection
from services import course_service

# 版本状态
VERSION_STATUS_DRAFT = "draft"
VERSION_STATUS_ACTIVE = "active"
VERSION_STATUS_SUPERSEDED = "superseded"

# 版本来源
VERSION_SOURCE_AI = "ai"
VERSION_SOURCE_REGENERATE = "regenerate"
VERSION_SOURCE_MANUAL = "manual"

# 计划状态
PLAN_STATUS_NOT_STARTED = "not_started"
PLAN_STATUS_IN_PROGRESS = "in_progress"
PLAN_STATUS_COMPLETED = "completed"
PLAN_STATUS_EXPIRED = "expired"

STATUS_LABELS = {
    PLAN_STATUS_NOT_STARTED: "未开始",
    PLAN_STATUS_IN_PROGRESS: "进行中",
    PLAN_STATUS_COMPLETED: "已完成",
    PLAN_STATUS_EXPIRED: "已过期",
}


def iso_today() -> str:
    return date.today().isoformat()


def parse_iso_date(value):
    """把 ISO 字符串解析为 date；非法或空返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def _json(text, default):
    if text is None:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _plan_from_row(row) -> dict:
    d = dict(row)
    d["preferences"] = _json(d.get("preferences_json"), [])
    d["study_on_exam_day"] = bool(d.get("study_on_exam_day"))
    d["daily_task_limit"] = int(d.get("daily_task_limit") or 0)
    d["weekly_study_days"] = int(d.get("weekly_study_days") or 7)
    d["daily_minutes"] = int(d.get("daily_minutes") or 0)
    total = int(d.pop("_total_tasks", d.get("total_tasks", 0)) or 0)
    done = int(d.pop("_completed_tasks", d.get("completed_tasks", 0)) or 0)
    d["total_tasks"] = total
    d["completed_tasks"] = done
    d["status"] = _plan_status(d, total, done)
    return d


def _plan_status(plan, total, completed) -> str:
    exam = parse_iso_date(plan.get("exam_date"))
    if exam is not None and date.today() > exam:
        return PLAN_STATUS_EXPIRED
    if total and completed >= total:
        return PLAN_STATUS_COMPLETED
    if completed > 0:
        return PLAN_STATUS_IN_PROGRESS
    return PLAN_STATUS_NOT_STARTED


def _task_from_row(row) -> dict:
    d = dict(row)
    d["knowledge_points"] = _json(d.get("knowledge_points_json"), [])
    d["question_ids"] = _json(d.get("question_ids_json"), [])
    d["ai_snapshot"] = _json(d.get("ai_snapshot_json"), None)
    d["is_completed"] = bool(d.get("is_completed"))
    d["user_modified"] = bool(d.get("user_modified"))
    d["duration_minutes"] = int(d.get("duration_minutes") or 0)
    d["day_index"] = int(d.get("day_index") or 0)
    return d


def _plan_tasks_subqueries():
    """当前版本任务数 / 已完成任务数子查询（用于计划列表）。"""
    total = (
        "(SELECT COUNT(*) FROM review_tasks t "
        "WHERE t.plan_id = p.id AND t.version_id = p.current_version_id)"
    )
    done = (
        "(SELECT COUNT(*) FROM review_tasks t "
        "WHERE t.plan_id = p.id AND t.version_id = p.current_version_id "
        "AND t.is_completed = 1)"
    )
    return total, done


def list_plans(course_id) -> list:
    total_sql, done_sql = _plan_tasks_subqueries()
    conn = get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT p.*, {total_sql} AS _total_tasks, {done_sql} AS _completed_tasks
            FROM review_plans p
            WHERE p.course_id = ?
            ORDER BY p.created_at DESC, p.id DESC
            """,
            (course_id,),
        ).fetchall()
        return [_plan_from_row(dict(r)) for r in rows]
    finally:
        conn.close()


def get_plan(plan_id, course_id=None) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM review_plans WHERE id = ?", (plan_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    plan = dict(row)
    if course_id is not None and int(plan["course_id"]) != int(course_id):
        return None
    # 补任务统计再套状态
    total, done = _count_current_tasks(plan_id)
    plan["_total_tasks"] = total
    plan["_completed_tasks"] = done
    return _plan_from_row(plan)


def _count_current_tasks(plan_id):
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN is_completed = 1 THEN 1 ELSE 0 END), 0) AS done
            FROM review_tasks
            WHERE plan_id = ? AND version_id =
                  (SELECT current_version_id FROM review_plans WHERE id = ?)
            """,
            (plan_id, plan_id),
        ).fetchone()
        return int(row["total"] or 0), int(row["done"] or 0)
    finally:
        conn.close()


def create_plan(
    course_id,
    name,
    start_date,
    exam_date,
    daily_minutes,
    daily_task_limit,
    weekly_study_days,
    study_on_exam_day,
    preferences,
) -> dict:
    course = course_service.get_course(course_id)
    if course is None:
        raise ValueError("课程不存在或已被删除。")
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO review_plans
                (course_id, name, start_date, exam_date, daily_minutes,
                 daily_task_limit, weekly_study_days, study_on_exam_day, preferences_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(course_id),
                (name or "").strip(),
                start_date,
                exam_date,
                int(daily_minutes),
                int(daily_task_limit or 0),
                int(weekly_study_days or 7),
                1 if study_on_exam_day else 0,
                json.dumps(preferences or [], ensure_ascii=False),
            ),
        )
        conn.commit()
        return get_plan(cur.lastrowid, course_id)
    finally:
        conn.close()


def update_plan(plan_id, course_id, *, name=None, exam_date=None, start_date=None,
                daily_minutes=None, daily_task_limit=None, weekly_study_days=None,
                study_on_exam_day=None, preferences=None) -> dict | None:
    plan = get_plan(plan_id, course_id)
    if plan is None:
        return None
    fields = {
        "name": plan["name"] if name is None else (name or "").strip(),
        "start_date": plan["start_date"] if start_date is None else start_date,
        "exam_date": plan["exam_date"] if exam_date is None else exam_date,
        "daily_minutes": plan["daily_minutes"] if daily_minutes is None else int(daily_minutes),
        "daily_task_limit": plan["daily_task_limit"] if daily_task_limit is None else int(daily_task_limit or 0),
        "weekly_study_days": plan["weekly_study_days"] if weekly_study_days is None else int(weekly_study_days or 7),
        "study_on_exam_day": (1 if plan["study_on_exam_day"] else 0) if study_on_exam_day is None else (1 if study_on_exam_day else 0),
        "preferences_json": plan["preferences_json"] if preferences is None else json.dumps(preferences or [], ensure_ascii=False),
    }
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE review_plans
            SET name = ?, start_date = ?, exam_date = ?, daily_minutes = ?,
                daily_task_limit = ?, weekly_study_days = ?, study_on_exam_day = ?,
                preferences_json = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ? AND course_id = ?
            """,
            (
                fields["name"], fields["start_date"], fields["exam_date"],
                fields["daily_minutes"], fields["daily_task_limit"],
                fields["weekly_study_days"], fields["study_on_exam_day"],
                fields["preferences_json"], plan_id, int(course_id),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_plan(plan_id, course_id)


def delete_plan(plan_id, course_id) -> bool:
    conn = get_connection()
    try:
        cur = conn.execute(
            "DELETE FROM review_plans WHERE id = ? AND course_id = ?",
            (plan_id, int(course_id)),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_versions(plan_id, course_id) -> list:
    plan = get_plan(plan_id, course_id)
    if plan is None:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM review_plan_versions WHERE plan_id = ? ORDER BY version_no DESC",
            (plan_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_version(version_id, course_id) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM review_plan_versions WHERE id = ?", (version_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    version = dict(row)
    plan = get_plan(version["plan_id"], course_id)
    if plan is None:
        return None
    return version


def get_current_version(plan_id, course_id) -> dict | None:
    plan = get_plan(plan_id, course_id)
    if plan is None or not plan.get("current_version_id"):
        return None
    return get_version(plan["current_version_id"], course_id)


def create_version(
    plan_id,
    course_id,
    source,
    params_snapshot,
    *,
    data_signature=None,
    ai_payload=None,
    ai_raw=None,
    progress_snapshot=None,
    task_count=0,
    note=None,
    model=None,
) -> dict:
    plan = get_plan(plan_id, course_id)
    if plan is None:
        raise ValueError("计划不存在或不属于当前课程。")
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT COALESCE(MAX(version_no), 0) AS mx FROM review_plan_versions WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()
        version_no = int(row["mx"] or 0) + 1
        cur = conn.execute(
            """
            INSERT INTO review_plan_versions
                (plan_id, version_no, source, status, params_snapshot_json,
                 data_signature, ai_payload_json, ai_raw_json, progress_snapshot_json,
                 task_count, note, model)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(plan_id), version_no, source, VERSION_STATUS_DRAFT,
                json.dumps(params_snapshot or {}, ensure_ascii=False),
                data_signature,
                json.dumps(ai_payload, ensure_ascii=False) if ai_payload is not None else None,
                json.dumps(ai_raw, ensure_ascii=False) if ai_raw is not None else None,
                json.dumps(progress_snapshot, ensure_ascii=False) if progress_snapshot is not None else None,
                int(task_count or 0), note, model,
            ),
        )
        version_id = cur.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_version(version_id, course_id)


def insert_tasks(plan_id, version_id, course_id, tasks) -> int:
    """在单事务内批量插入任务；任何一条失败整体回滚。"""
    plan = get_plan(plan_id, course_id)
    if plan is None:
        raise ValueError("计划不存在或不属于当前课程。")
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        vrow = conn.execute(
            "SELECT plan_id FROM review_plan_versions WHERE id = ?", (version_id,)
        ).fetchone()
        if vrow is None or int(vrow["plan_id"]) != int(plan_id):
            raise ValueError("版本与计划不一致。")
        count = 0
        for t in tasks:
            snapshot = {
                "planned_date": t.get("planned_date"),
                "day_index": t.get("day_index"),
                "title": t.get("title"),
                "goal": t.get("goal"),
                "duration_minutes": t.get("duration_minutes"),
                "content": t.get("content"),
                "method": t.get("method"),
                "knowledge_points": t.get("knowledge_points") or [],
                "question_ids": t.get("question_ids") or [],
            }
            conn.execute(
                """
                INSERT INTO review_tasks
                    (plan_id, version_id, day_index, planned_date, title, goal,
                     duration_minutes, content, method, knowledge_points_json,
                     question_ids_json, is_completed, completed_at, ai_snapshot_json,
                     user_modified, order_index)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, 0, ?)
                """,
                (
                    int(plan_id), int(version_id),
                    int(t.get("day_index") or 0), t.get("planned_date"),
                    t.get("title"), t.get("goal"),
                    int(t.get("duration_minutes") or 0), t.get("content"), t.get("method"),
                    json.dumps(t.get("knowledge_points") or [], ensure_ascii=False),
                    json.dumps(t.get("question_ids") or [], ensure_ascii=False),
                    json.dumps(snapshot, ensure_ascii=False),
                    int(t.get("order_index") or 0),
                ),
            )
            count += 1
        conn.execute(
            "UPDATE review_plan_versions SET task_count = ? WHERE id = ?",
            (count, version_id),
        )
        conn.commit()
        return count
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def create_version_with_tasks(
    plan_id,
    course_id,
    source,
    params_snapshot,
    tasks,
    *,
    data_signature=None,
    ai_payload=None,
    ai_raw=None,
    progress_snapshot=None,
    note=None,
    model=None,
) -> dict:
    """原子创建「版本 + 其任务」：单事务内完成，任何一步失败整体回滚，不留半成品。"""
    plan = get_plan(plan_id, course_id)
    if plan is None:
        raise ValueError("计划不存在或不属于当前课程。")
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT COALESCE(MAX(version_no), 0) AS mx FROM review_plan_versions WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()
        version_no = int(row["mx"] or 0) + 1
        cur = conn.execute(
            """
            INSERT INTO review_plan_versions
                (plan_id, version_no, source, status, params_snapshot_json,
                 data_signature, ai_payload_json, ai_raw_json, progress_snapshot_json,
                 task_count, note, model)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(plan_id), version_no, source, VERSION_STATUS_DRAFT,
                json.dumps(params_snapshot or {}, ensure_ascii=False),
                data_signature,
                json.dumps(ai_payload, ensure_ascii=False) if ai_payload is not None else None,
                json.dumps(ai_raw, ensure_ascii=False) if ai_raw is not None else None,
                json.dumps(progress_snapshot, ensure_ascii=False) if progress_snapshot is not None else None,
                len(tasks or []), note, model,
            ),
        )
        version_id = cur.lastrowid
        for t in tasks or []:
            snapshot = {
                "planned_date": t.get("planned_date"),
                "day_index": t.get("day_index"),
                "title": t.get("title"),
                "goal": t.get("goal"),
                "duration_minutes": t.get("duration_minutes"),
                "content": t.get("content"),
                "method": t.get("method"),
                "knowledge_points": t.get("knowledge_points") or [],
                "question_ids": t.get("question_ids") or [],
            }
            conn.execute(
                """
                INSERT INTO review_tasks
                    (plan_id, version_id, day_index, planned_date, title, goal,
                     duration_minutes, content, method, knowledge_points_json,
                     question_ids_json, is_completed, completed_at, ai_snapshot_json,
                     user_modified, order_index)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, 0, ?)
                """,
                (
                    int(plan_id), int(version_id),
                    int(t.get("day_index") or 0), t.get("planned_date"),
                    t.get("title"), t.get("goal"),
                    int(t.get("duration_minutes") or 0), t.get("content"), t.get("method"),
                    json.dumps(t.get("knowledge_points") or [], ensure_ascii=False),
                    json.dumps(t.get("question_ids") or [], ensure_ascii=False),
                    json.dumps(snapshot, ensure_ascii=False),
                    int(t.get("order_index") or 0),
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_version(version_id, course_id)


def activate_version(plan_id, version_id, course_id) -> dict | None:
    """激活某个版本为当前版本（事务）；当前版本必须属于当前计划。"""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prow = conn.execute(
            "SELECT * FROM review_plans WHERE id = ? AND course_id = ?",
            (plan_id, int(course_id)),
        ).fetchone()
        if prow is None:
            raise ValueError("计划不存在或不属于当前课程。")
        vrow = conn.execute(
            "SELECT * FROM review_plan_versions WHERE id = ? AND plan_id = ?",
            (version_id, plan_id),
        ).fetchone()
        if vrow is None:
            raise ValueError("版本不存在或不属于当前计划。")
        conn.execute(
            "UPDATE review_plan_versions SET status = ? WHERE plan_id = ? AND status = ?",
            (VERSION_STATUS_SUPERSEDED, plan_id, VERSION_STATUS_ACTIVE),
        )
        conn.execute(
            "UPDATE review_plan_versions SET status = ? WHERE id = ?",
            (VERSION_STATUS_ACTIVE, version_id),
        )
        conn.execute(
            "UPDATE review_plans SET current_version_id = ?, updated_at = datetime('now', 'localtime') "
            "WHERE id = ?",
            (version_id, plan_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_plan(plan_id, course_id)


def list_tasks(plan_id, version_id=None, course_id=None) -> list:
    """列出任务；未指定版本时取当前版本。"""
    plan = get_plan(plan_id, course_id) if course_id is not None else get_plan(plan_id)
    if plan is None:
        return []
    if version_id is None:
        version_id = plan.get("current_version_id")
    if not version_id:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT * FROM review_tasks
            WHERE plan_id = ? AND version_id = ?
            ORDER BY planned_date ASC, order_index ASC, id ASC
            """,
            (plan_id, version_id),
        ).fetchall()
        return [_task_from_row(dict(r)) for r in rows]
    finally:
        conn.close()


def get_task(task_id, course_id) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM review_tasks WHERE id = ?", (task_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    task = dict(row)
    plan = get_plan(task["plan_id"], course_id)
    if plan is None:
        return None
    return _task_from_row(task)


def create_task(plan_id, course_id, *, version_id=None, planned_date, day_index,
                title, goal=None, duration_minutes=0, content=None, method=None,
                knowledge_points=None, question_ids=None, order_index=0) -> dict:
    """手动新增任务（无 AI 快照），默认加入当前版本。"""
    plan = get_plan(plan_id, course_id)
    if plan is None:
        raise ValueError("计划不存在或不属于当前课程。")
    if version_id is None:
        version_id = plan.get("current_version_id")
    if not version_id:
        raise ValueError("计划尚未激活任何版本，无法手动添加任务。")
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        vrow = conn.execute(
            "SELECT plan_id FROM review_plan_versions WHERE id = ?", (version_id,)
        ).fetchone()
        if vrow is None or int(vrow["plan_id"]) != int(plan_id):
            raise ValueError("版本与计划不一致。")
        cur = conn.execute(
            """
            INSERT INTO review_tasks
                (plan_id, version_id, day_index, planned_date, title, goal,
                 duration_minutes, content, method, knowledge_points_json,
                 question_ids_json, is_completed, completed_at, ai_snapshot_json,
                 user_modified, order_index)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL, 0, ?)
            """,
            (
                int(plan_id), int(version_id), int(day_index or 0), planned_date,
                title, goal, int(duration_minutes or 0), content, method,
                json.dumps(knowledge_points or [], ensure_ascii=False),
                json.dumps(question_ids or [], ensure_ascii=False),
                int(order_index or 0),
            ),
        )
        conn.commit()
        task_id = cur.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_task(task_id, course_id)


_TASK_EDITABLE = ("planned_date", "day_index", "title", "goal", "duration_minutes",
                  "content", "method", "knowledge_points", "question_ids", "order_index")


def update_task(task_id, course_id, **fields) -> dict:
    """编辑任务；任何字段变更都标记 user_modified，保留 ai_snapshot 原始建议。"""
    task = get_task(task_id, course_id)
    if task is None:
        raise ValueError("任务不存在或不属于当前课程。")
    allowed = {k: v for k, v in fields.items() if k in _TASK_EDITABLE}
    merged = dict(task)
    merged.update(allowed)
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE review_tasks
            SET planned_date = ?, day_index = ?, title = ?, goal = ?,
                duration_minutes = ?, content = ?, method = ?,
                knowledge_points_json = ?, question_ids_json = ?,
                order_index = ?, user_modified = 1, updated_at = datetime('now', 'localtime')
            WHERE id = ? AND plan_id = ? AND version_id = ?
            """,
            (
                merged["planned_date"], int(merged["day_index"] or 0), merged["title"],
                merged.get("goal"), int(merged.get("duration_minutes") or 0),
                merged.get("content"), merged.get("method"),
                json.dumps(merged.get("knowledge_points") or [], ensure_ascii=False),
                json.dumps(merged.get("question_ids") or [], ensure_ascii=False),
                int(merged.get("order_index") or 0),
                task_id, task["plan_id"], task["version_id"],
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_task(task_id, course_id)


def set_task_completed(task_id, course_id, completed: bool) -> dict:
    task = get_task(task_id, course_id)
    if task is None:
        raise ValueError("任务不存在或不属于当前课程。")
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE review_tasks
            SET is_completed = ?, completed_at = ?,
                updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (
                1 if completed else 0,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S") if completed else None,
                task_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_task(task_id, course_id)


def delete_task(task_id, course_id) -> bool:
    task = get_task(task_id, course_id)
    if task is None:
        return False
    conn = get_connection()
    try:
        cur = conn.execute("DELETE FROM review_tasks WHERE id = ?", (task_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def summarize_tasks(tasks, today=None) -> dict:
    """对任务列表做纯函数统计（总数/完成/进度/今日/逾期/未来），不访问数据库。"""
    base = today or date.today()
    today_str = base.isoformat()
    total = len(tasks)
    completed = sum(1 for t in tasks if t.get("is_completed"))
    today_tasks = [t for t in tasks if t["planned_date"] == today_str]
    overdue = [t for t in tasks if t["planned_date"] < today_str and not t["is_completed"]]
    upcoming = [t for t in tasks if t["planned_date"] > today_str]
    upcoming.sort(key=lambda t: (t["planned_date"], t.get("order_index") or 0, t.get("id") or 0))
    return {
        "total": total,
        "completed": completed,
        "progress": round(completed / total, 4) if total else 0.0,
        "today_tasks": today_tasks,
        "overdue_tasks": overdue,
        "upcoming_tasks": upcoming,
    }


def resolve_kp_refs(kp_refs, course_id) -> list:
    """校验任务引用的知识点关联行是否仍有效，返回每个 ref 附 stale 标记。

    原关联（question_knowledge_points.id）已失效时标记 stale=True，供页面
    明确提示「原关联已失效」；绝不自动错误改绑其他知识点。
    """
    if not kp_refs:
        return []
    all_ids = []
    for r in kp_refs:
        all_ids.extend(r.get("qkp_ids") or [])
    valid = set()
    if all_ids:
        conn = get_connection()
        try:
            ph = ",".join("?" for _ in all_ids)
            rows = conn.execute(
                f"SELECT qkp.id FROM question_knowledge_points qkp "
                f"JOIN questions q ON q.id = qkp.question_id "
                f"WHERE qkp.id IN ({ph}) AND q.course_id = ?",
                all_ids + [int(course_id)],
            ).fetchall()
        finally:
            conn.close()
        valid = {r["id"] for r in rows}
    out = []
    for r in kp_refs:
        ids = r.get("qkp_ids") or []
        ref = dict(r)
        ref["stale"] = not any(i in valid for i in ids)
        out.append(ref)
    return out


def recompute_day_indices(plan_id, version_id=None, course_id=None) -> None:
    """按日期顺序重算任务的 day_index（第 N 个复习日），用于手动改日期后保持正确。"""
    tasks = list_tasks(plan_id, version_id, course_id)
    if not tasks:
        return
    ordered = sorted({t["planned_date"] for t in tasks})
    rank = {ds: i + 1 for i, ds in enumerate(ordered)}
    conn = get_connection()
    try:
        for t in tasks:
            conn.execute(
                "UPDATE review_tasks SET day_index = ? WHERE id = ?",
                (rank[t["planned_date"]], t["id"]),
            )
        conn.commit()
    finally:
        conn.close()
