# -*- coding: utf-8 -*-
"""
复习计划 AI 编排与校验（第四模块）。

职责：
- 只基于真实数据组装上下文（知识点/题目/试卷/年份/考频，全部来自数据库）；
- 构造提示词并调用统一 AI 服务（用户主动触发，绝不自动调用）；
- 解析 AI 返回 JSON，做结构与业务校验；
- 校验通过后原子创建「版本 + 任务」（草稿，等待用户确认后激活）。

安全红线：
- 只引用输入白名单里的 question_ids 与知识点名称，绝不编造；
- 跨课程引用视为严重校验错误，拒绝本次生成；
- 无效可选题目引用剔除并提示；超出日期/时长/任务数限制直接拒绝；
- 校验失败不写库；生成失败不影响已有计划与版本。
"""
import json
import re
from datetime import date

from database import get_connection
from services import (
    ai_service,
    analysis_service,
    api_settings_service,
    course_service,
    question_service,
    review_plan_service as rps,
)

PROMPT_VERSION = "review-plan-v1"
AI_MAX_OUTPUT_TOKENS = 8000
AI_TEMPERATURE = 0.3
# 复习计划生成专用超时：连接 10s、读取 600s（其余 AI 功能仍用 ai_service 默认值）。
AI_TIMEOUT = (10, 600)

_SYSTEM_PROMPT = """你是通用大学课程期末复习规划助手。你会收到程序计算的确定性数据（JSON）：
课程真实知识点及其覆盖题目数/跨年跨试卷统计、试卷年份、题型分布、真实题目白名单（含 question_id 与知识点名称），以及（重新生成时）当前计划的已完成/未完成/逾期进度。

硬性规则：
1. 只能引用输入中给出的 question_ids 与 knowledge_points 名称；严禁编造任何知识点名称、题目 ID、考频、年份、试卷或题目内容。
2. 复习偏好仅作为排序/侧重依据；若某偏好无对应数据（如无考情则无法"高频优先"），应忽略并在 notes 中说明，不得编造考频。
3. 任务日期必须在 start_date 与 exam_date 之间（含端点）。若 study_on_exam_day=false，考试当天(exam_date)不得安排任务。
4. 每天任务总时长不得超过 daily_minutes 分钟；单个任务不得超过 daily_minutes；若 daily_task_limit>0，每天任务数不超过该值；每周安排学习的日期数不超过 weekly_study_days（其余为休息日）。
5. 需安排：重点知识点优先、跨年高频考点多花时间、真题练习、阶段性回顾、考试前复习与巩固；适当重复复习重要知识点，避免每个知识点只出现一次。
6. 重新生成时：参考 progress 中已完成/未完成/逾期任务；已完成内容若需再次安排，title 必须标注"（巩固/间隔复习）"；不得编造用户的薄弱点或掌握程度（系统没有这类数据）。
7. 若数据不足（无知识点、无试卷、无年份等），明确在 notes 说明依据与局限，不要把未知当事实。
8. 复习内容(content)与方法(method)使用中文 Markdown，可含 LaTeX 公式（$...$ 或 $$...$$）；不要输出 HTML/JS。
9. 严格只输出一个 JSON 对象，不要 Markdown 代码块、不要解释。结构：
{"summary":"...","notes":["..."],"tasks":[{"date":"YYYY-MM-DD","title":"...","goal":"...","duration_minutes":60,"content":"...","method":"...","knowledge_points":["知识点名称"],"question_ids":[1,2]}]}
10. knowledge_points 只能用输入 knowledge_points 里出现过的名称；question_ids 只能用 question_whitelist 里出现过的 id；没有可关联题目时 question_ids 可为空数组，但不得填不存在的 id。"""


def _input_limit(settings) -> int:
    try:
        return int((settings or {}).get("max_input_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def _excerpt(text, limit=120) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "…"


def _extract_json(content):
    if not isinstance(content, str) or not content.strip():
        raise ValueError("AI 未返回内容。")
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for idx, ch in enumerate(text):
            if ch in "[{":
                try:
                    obj, _ = decoder.raw_decode(text[idx:])
                    return obj
                except json.JSONDecodeError:
                    continue
        raise ValueError("AI 返回内容不是有效 JSON。")


def _build_id_lookup(course_id) -> dict:
    """构造当前课程「知识点名称 ↔ 关联行 ID ↔ 题目 ID」的真实映射。"""
    pdfs = course_service.list_pdfs(course_id)
    questions = []
    for pdf in pdfs:
        questions.extend(question_service.list_questions_for_analysis(pdf["id"]))
    kp_by_name = {}
    q_by_id = {}
    for q in questions:
        kps = question_service.get_knowledge_points(q["id"])
        q_by_id[q["id"]] = {"question": q, "knowledge_points": kps}
        for kp in kps:
            key = question_service.normalize_knowledge_point_name(kp.get("knowledge_point"))
            if not key:
                continue
            entry = kp_by_name.setdefault(
                key,
                {
                    "name": question_service._clean_knowledge_point_name(kp.get("knowledge_point")),
                    "qkp_ids": set(),
                    "question_ids": set(),
                    "sources": set(),
                    "verified": False,
                },
            )
            entry["qkp_ids"].add(kp["id"])
            entry["question_ids"].add(q["id"])
            entry["sources"].add(kp.get("source") or "manual")
            if kp.get("verified"):
                entry["verified"] = True
    return {"questions": questions, "q_by_id": q_by_id, "kp_by_name": kp_by_name}


def list_course_kp_names(course_id) -> list:
    """当前课程的知识点展示名（去重排序），供手动编辑任务选择。"""
    lookup = _build_id_lookup(course_id)
    return sorted({e["name"] for e in lookup["kp_by_name"].values()})


def map_kp_names(names, course_id) -> list:
    """把知识点名称列表映射为真实引用（name/source/verified/qkp_ids），仅保留真实存在的。"""
    lookup = _build_id_lookup(course_id)
    kp_by_name = lookup["kp_by_name"]
    refs = []
    seen = set()
    for name in names or []:
        clean = str(name or "").strip()
        key = question_service.normalize_knowledge_point_name(clean)
        entry = kp_by_name.get(key)
        if entry is None or key in seen:
            continue
        seen.add(key)
        refs.append(
            {
                "name": entry["name"],
                "source": _source_label(entry["sources"]),
                "verified": entry["verified"],
                "qkp_ids": sorted(entry["qkp_ids"]),
            }
        )
    return refs


def list_course_question_options(course_id) -> list:
    """当前课程的有效题目选项 [(id, label)]，供手动编辑任务选择。"""
    lookup = _build_id_lookup(course_id)
    opts = []
    for qid, item in lookup["q_by_id"].items():
        q = item["question"]
        label = f"#{qid} {q.get('question_no') or '—'} {q.get('question_type') or '未知'} {_excerpt(q.get('stem'), 24)}"
        opts.append((qid, label))
    opts.sort(key=lambda x: x[0])
    return opts


def _build_progress(plan_id, course_id) -> dict:
    tasks = rps.list_tasks(plan_id, None, course_id)
    summary = rps.summarize_tasks(tasks)

    def brief(t):
        return {
            "date": t["planned_date"],
            "title": t["title"],
            "duration_minutes": t["duration_minutes"],
            "knowledge_points": [kp["name"] for kp in t.get("knowledge_points") or []],
        }

    today_str = rps.iso_today()
    return {
        "completed_tasks": [brief(t) for t in tasks if t.get("is_completed")],
        "incomplete_tasks": [
            brief(t) for t in tasks if not t.get("is_completed") and t["planned_date"] >= today_str
        ],
        "overdue_tasks": [brief(t) for t in summary["overdue_tasks"]],
    }


def precheck(course_id, exam_date, daily_minutes) -> dict:
    """生成前合理性检查：数据充分性、考试日期、每日时长、时间是否明显不足。"""
    errors = []
    warnings = []
    stats = analysis_service.compute_course_analysis(course_id)
    if stats["valid_question_count"] == 0:
        errors.append(
            "当前课程没有符合分析条件的有效题目（需已确认、内容有效且题干非空），"
            "无法生成复习计划。请先到「PDF 解析」完成题目确认与复核。"
        )
    exam = rps.parse_iso_date(exam_date)
    remaining = None
    if exam is None:
        errors.append("考试日期无效。")
    else:
        remaining = (exam - date.today()).days
        if remaining <= 0:
            errors.append("考试日期必须晚于今天（剩余备考天数不足）。")
        elif remaining < 3:
            warnings.append(f"剩余备考时间仅 {remaining} 天，可能无法覆盖全部知识点，计划将量力安排。")
    if int(daily_minutes or 0) < 30:
        errors.append("每天预计复习时长不能少于 30 分钟。")
    if stats["valid_question_count"] > 0 and stats["valid_with_knowledge_point_count"] == 0:
        warnings.append(
            "当前课程没有已保存的知识点，将基于题型/章节生成有限计划，无法按高频考点优先。"
        )
    if stats["valid_question_count"] > 0 and exam is not None and remaining and remaining > 0:
        capacity = remaining * int(daily_minutes or 0)
        est = len(stats["knowledge_points"]) * 30 + stats["valid_question_count"] * 2
        if est > capacity * 1.5:
            warnings.append(
                f"粗略估计复习量约 {est} 分钟，而可用时间约 {capacity} 分钟，"
                "时间可能不足；计划将优先高频考点，可能无法覆盖全部内容。"
            )
    return {"ok": not errors, "errors": errors, "warnings": warnings, "stats": stats}


def _assemble_context(plan, progress, stats, id_lookup) -> dict:
    kps = []
    for kp in stats["knowledge_points"]:
        kps.append(
            {
                "name": kp["knowledge_point"],
                "question_count": kp["question_count"],
                "ratio": kp["ratio"],
                "paper_count": kp["paper_count"],
                "year_count": kp["year_count"],
                "years": kp["years"],
                "cross_year": kp["cross_year"],
            }
        )
    whitelist = []
    for qid, item in id_lookup["q_by_id"].items():
        q = item["question"]
        kp_names = [
            question_service._clean_knowledge_point_name(kp["knowledge_point"])
            for kp in item["knowledge_points"]
            if kp.get("knowledge_point")
        ]
        whitelist.append(
            {
                "id": qid,
                "no": q.get("question_no") or "",
                "type": q.get("question_type") or "未知",
                "stem_excerpt": _excerpt(q.get("stem"), 120),
                "knowledge_points": kp_names[:6],
            }
        )
    whitelist.sort(key=lambda x: x["id"])
    exam = rps.parse_iso_date(plan["exam_date"])
    remaining = (exam - date.today()).days if exam else 0
    return {
        "course_name": stats["course_name"],
        "start_date": plan["start_date"],
        "exam_date": plan["exam_date"],
        "remaining_days": remaining,
        "daily_minutes": plan["daily_minutes"],
        "daily_task_limit": plan["daily_task_limit"],
        "weekly_study_days": plan["weekly_study_days"],
        "study_on_exam_day": plan["study_on_exam_day"],
        "preferences": plan["preferences"],
        "data_case": stats["case"],
        "data_case_label": stats["case_label"],
        "limitations": stats["limitations"],
        "knowledge_points": kps,
        "papers": [
            {"name": p["name"], "year": p["year"], "valid_question_count": p["valid_question_count"]}
            for p in stats["papers"]
        ],
        "question_type_distribution": stats["question_type_distribution"],
        "question_whitelist": whitelist,
        "progress": progress,
    }


def _build_payload(context, kp_limit, question_limit) -> dict:
    return {
        "course_name": context["course_name"],
        "start_date": context["start_date"],
        "exam_date": context["exam_date"],
        "remaining_days": context["remaining_days"],
        "daily_minutes": context["daily_minutes"],
        "daily_task_limit": context["daily_task_limit"],
        "weekly_study_days": context["weekly_study_days"],
        "study_on_exam_day": context["study_on_exam_day"],
        "preferences": context["preferences"],
        "data_case": context["data_case"],
        "data_case_label": context["data_case_label"],
        "limitations": context["limitations"],
        "knowledge_points": context["knowledge_points"][:kp_limit] if kp_limit > 0 else [],
        "knowledge_points_total": len(context["knowledge_points"]),
        "papers": context["papers"][:20],
        "question_type_distribution": context["question_type_distribution"],
        "question_whitelist": (
            context["question_whitelist"][:question_limit] if question_limit > 0 else []
        ),
        "question_whitelist_total": len(context["question_whitelist"]),
        "progress": context["progress"],
    }


def build_messages(context, settings) -> tuple:
    """按 max_input_tokens 分档裁剪上下文，构造请求消息；返回 (messages, payload)。"""
    limit = _input_limit(settings)
    if limit <= 0:
        raise ai_service.AIServiceError(
            "API 设置中的最大输入 Token 数无效，请到「我的课程 → API 设置」重新保存。"
        )
    system_message = {"role": "system", "content": _SYSTEM_PROMPT}
    variants = [(30, 120), (20, 80), (12, 60), (8, 40), (5, 25), (3, 15)]
    last_estimate = 0
    for kp_limit, q_limit in variants:
        payload = _build_payload(context, kp_limit, q_limit)
        messages = [
            system_message,
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, sort_keys=True)},
        ]
        last_estimate = ai_service.estimate_input_tokens(messages)
        if last_estimate <= limit:
            return messages, payload
    raise ai_service.AIServiceError(
        f"复习计划上下文较大，预计输入约 {last_estimate} tokens，超过已设置的最大输入 Token 数"
        f"（{limit}）。请到「我的课程 → API 设置」调大上限后重试。"
    )


def parse_plan_payload(ai_text) -> dict:
    data = _extract_json(ai_text)
    if not isinstance(data, dict):
        raise ValueError("AI 返回结构错误：顶层应为 JSON 对象。")
    return data


def _validate_knowledge_points(names, kp_by_name):
    errors = []
    refs = []
    for name in names or []:
        if isinstance(name, dict):
            name = name.get("knowledge_point") or name.get("name")
        clean = str(name or "").strip()
        if not clean:
            continue
        key = question_service.normalize_knowledge_point_name(clean)
        entry = kp_by_name.get(key)
        if entry is None:
            errors.append(f"知识点「{clean}」在当前课程中不存在（可能编造或跨课程），拒绝本次生成")
            continue
        refs.append(
            {
                "name": entry["name"],
                "source": _source_label(entry["sources"]),
                "verified": entry["verified"],
                "qkp_ids": sorted(entry["qkp_ids"]),
            }
        )
    # 同名知识点聚合：同一任务内相同名称只保留一条
    dedup = {}
    for ref in refs:
        key = question_service.normalize_knowledge_point_name(ref["name"])
        if key in dedup:
            prev = dedup[key]
            prev["qkp_ids"] = sorted(set(prev["qkp_ids"]) | set(ref["qkp_ids"]))
            prev["verified"] = prev["verified"] or ref["verified"]
        else:
            dedup[key] = ref
    return list(dedup.values()), errors


def _source_label(sources) -> str:
    srcs = sorted({s or "manual" for s in sources})
    if srcs == ["manual"]:
        return "人工"
    if srcs == ["ai"]:
        return "AI"
    if set(srcs) == {"ai", "manual"}:
        return "人工+AI"
    return "、".join(srcs)


def _validate_question_refs(raw_ids, course_id, valid_ids):
    ids = []
    for i in raw_ids or []:
        try:
            ids.append(int(i))
        except (TypeError, ValueError):
            pass
    if not ids:
        return [], [], []
    errors = []
    warnings = []
    conn = get_connection()
    try:
        ph = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT id, course_id FROM questions WHERE id IN ({ph})", ids
        ).fetchall()
    finally:
        conn.close()
    by_id = {r["id"]: r for r in rows}
    clean = []
    for qid in ids:
        row = by_id.get(qid)
        if row is None:
            warnings.append(f"题目 {qid} 不存在，已剔除该引用")
            continue
        if int(row["course_id"]) != int(course_id):
            errors.append(f"题目 {qid} 属于其他课程（跨课程引用），拒绝本次生成")
            continue
        if qid not in valid_ids:
            warnings.append(f"题目 {qid} 非有效题目，已剔除该引用")
            continue
        clean.append(qid)
    return clean, errors, warnings


def validate_plan_payload(
    payload,
    *,
    course_id,
    start_date,
    exam_date,
    daily_minutes,
    daily_task_limit,
    weekly_study_days,
    study_on_exam_day,
    id_lookup,
):
    """校验 AI 返回的计划结构；返回 (tasks, errors, warnings)。errors 非空即拒绝。"""
    errors = []
    warnings = []
    tasks_raw = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(tasks_raw, list) or not tasks_raw:
        return None, ["AI 返回缺少非空 tasks 列表。"], []
    start = rps.parse_iso_date(start_date)
    exam = rps.parse_iso_date(exam_date)
    if start is None or exam is None:
        return None, ["计划日期无效。"], []
    if exam < start:
        return None, ["考试日期早于计划开始日期。"], []

    kp_by_name = id_lookup["kp_by_name"]
    valid_ids = set(id_lookup["q_by_id"].keys())
    cleaned = []
    per_day_duration = {}
    per_day_count = {}
    study_dates = set()
    for idx, t in enumerate(tasks_raw):
        prefix = f"任务#{idx + 1}"
        if not isinstance(t, dict):
            errors.append(f"{prefix} 不是对象。")
            continue
        d = rps.parse_iso_date(t.get("date"))
        if d is None:
            errors.append(f"{prefix} 日期缺失或格式错误。")
            continue
        if d < start or d > exam:
            errors.append(f"{prefix} 日期 {t.get('date')} 超出计划范围（{start} ~ {exam}）。")
            continue
        if not study_on_exam_day and d == exam:
            errors.append(f"{prefix} 考试当天不允许安排任务（study_on_exam_day=false）。")
            continue
        title = str(t.get("title") or "").strip()
        if not title:
            errors.append(f"{prefix} 缺少复习主题 title。")
            continue
        try:
            dur = int(t.get("duration_minutes"))
        except (TypeError, ValueError):
            dur = 0
        if dur <= 0:
            errors.append(f"{prefix} 时长 duration_minutes 必须大于 0。")
            continue
        if dur > daily_minutes:
            errors.append(f"{prefix} 单任务时长 {dur} 分钟超过每日上限 {daily_minutes} 分钟。")
            continue
        kp_refs, kp_errs = _validate_knowledge_points(t.get("knowledge_points"), kp_by_name)
        if kp_errs:
            errors.extend(f"{prefix} {e}" for e in kp_errs)
            continue
        qids, qerrs, qwarns = _validate_question_refs(t.get("question_ids"), course_id, valid_ids)
        if qerrs:
            errors.extend(f"{prefix} {e}" for e in qerrs)
            continue
        warnings.extend(f"{prefix} {w}" for w in qwarns)

        date_str = d.isoformat()
        per_day_duration[date_str] = per_day_duration.get(date_str, 0) + dur
        per_day_count[date_str] = per_day_count.get(date_str, 0) + 1
        study_dates.add(date_str)
        cleaned.append(
            {
                "planned_date": date_str,
                "day_index": 0,
                "title": title,
                "goal": str(t.get("goal") or "").strip() or None,
                "duration_minutes": dur,
                "content": str(t.get("content") or "").strip() or None,
                "method": str(t.get("method") or "").strip() or None,
                "knowledge_points": kp_refs,
                "question_ids": qids,
                "order_index": idx,
            }
        )
    if errors:
        return None, errors, warnings

    for date_str, total_dur in per_day_duration.items():
        if total_dur > daily_minutes:
            errors.append(f"{date_str} 当日任务总时长 {total_dur} 分钟超过每日上限 {daily_minutes} 分钟。")
        cnt = per_day_count[date_str]
        if daily_task_limit > 0 and cnt > daily_task_limit:
            errors.append(f"{date_str} 当日任务数 {cnt} 超过每日上限 {daily_task_limit}。")
    if 0 < weekly_study_days < 7:
        week_days = {}
        for ds in study_dates:
            d = date.fromisoformat(ds)
            wk = d.isocalendar()[:2]
            week_days.setdefault(wk, set()).add(ds)
        for wk, ds_set in week_days.items():
            if len(ds_set) > weekly_study_days:
                errors.append(f"第 {wk[1]} 周安排学习 {len(ds_set)} 天，超过每周上限 {weekly_study_days} 天。")
    if errors:
        return None, errors, warnings

    ordered_dates = sorted({t["planned_date"] for t in cleaned})
    day_rank = {ds: i + 1 for i, ds in enumerate(ordered_dates)}
    for t in cleaned:
        t["day_index"] = day_rank[t["planned_date"]]
    return cleaned, [], warnings


def generate_and_save(course_id, plan_id) -> dict:
    """生成复习计划（AI 调用 + 校验 + 原子落库为草稿版本）。"""
    plan = rps.get_plan(plan_id, course_id)
    if plan is None:
        return {"ok": False, "error": "计划不存在或不属于当前课程。"}

    pre = precheck(course_id, plan["exam_date"], plan["daily_minutes"])
    if not pre["ok"]:
        return {"ok": False, "error": "；".join(pre["errors"]), "warnings": pre["warnings"]}

    source = rps.VERSION_SOURCE_REGENERATE if plan.get("current_version_id") else rps.VERSION_SOURCE_AI
    progress = _build_progress(plan_id, course_id) if source == rps.VERSION_SOURCE_REGENERATE else None
    id_lookup = _build_id_lookup(course_id)
    context = _assemble_context(plan, progress, pre["stats"], id_lookup)

    settings = api_settings_service.get_settings()
    if not api_settings_service.is_configured(settings):
        return {"ok": False, "error": "尚未配置 API，请先到「我的课程 → API 设置」填写并保存 Base URL、API Key 和模型名称。"}

    try:
        messages, payload = build_messages(context, settings)
        content = ai_service.chat_completion(
            messages,
            max_tokens=AI_MAX_OUTPUT_TOKENS,
            temperature=AI_TEMPERATURE,
            timeout=AI_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"AI 调用失败：{exc}", "warnings": pre["warnings"]}

    try:
        payload_out = parse_plan_payload(content)
    except ValueError as exc:
        return {"ok": False, "error": f"AI 返回解析失败：{exc}", "warnings": pre["warnings"]}

    tasks, errors, warnings = validate_plan_payload(
        payload_out,
        course_id=course_id,
        start_date=plan["start_date"],
        exam_date=plan["exam_date"],
        daily_minutes=plan["daily_minutes"],
        daily_task_limit=plan["daily_task_limit"],
        weekly_study_days=plan["weekly_study_days"],
        study_on_exam_day=plan["study_on_exam_day"],
        id_lookup=id_lookup,
    )
    all_warnings = list(pre["warnings"]) + list(warnings)
    if errors:
        return {
            "ok": False,
            "error": "AI 结果校验失败：" + "；".join(errors),
            "warnings": all_warnings,
            "ai_raw": payload_out,
        }

    params_snapshot = {
        "start_date": plan["start_date"],
        "exam_date": plan["exam_date"],
        "daily_minutes": plan["daily_minutes"],
        "daily_task_limit": plan["daily_task_limit"],
        "weekly_study_days": plan["weekly_study_days"],
        "study_on_exam_day": plan["study_on_exam_day"],
        "preferences": plan["preferences"],
        "prompt_version": PROMPT_VERSION,
    }
    try:
        version = rps.create_version_with_tasks(
            plan_id,
            course_id,
            source,
            params_snapshot,
            tasks,
            data_signature=pre["stats"]["data_signature"],
            ai_payload=payload,
            ai_raw=payload_out,
            progress_snapshot=progress,
            note="；".join(all_warnings) or None,
            model=(settings.get("model") or "").strip(),
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"保存计划失败：{exc}", "warnings": all_warnings}

    return {
        "ok": True,
        "version": version,
        "tasks": tasks,
        "warnings": all_warnings,
        "ai_raw": payload_out,
        "data_summary": {
            "course_name": pre["stats"]["course_name"],
            "valid_question_count": pre["stats"]["valid_question_count"],
            "knowledge_point_count": len(pre["stats"]["knowledge_points"]),
            "case": pre["stats"]["case"],
            "case_label": pre["stats"]["case_label"],
            "limitations": pre["stats"]["limitations"],
        },
    }
