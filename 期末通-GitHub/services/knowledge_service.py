# -*- coding: utf-8 -*-
"""
AI 知识点识别服务（3.4）。

约束：
- 只处理 question_service.list_questions_for_analysis(pdf_id) 返回的题目；
- 每道题单独请求 AI，只发送题干、选项和可选的本题目裁剪图，
  不发送整份 PDF、页面图、原始 OCR 行或其他题目；
- 使用 API 设置中的模型、Key 与 max_input_tokens；
- 单题失败只影响该题，已有知识点和识别状态保持不变；
- AI 结果通过 question_service.replace_ai_knowledge_points 安全对账写入，
  不覆盖人工知识点或已人工确认的 AI 知识点。
"""
import base64
import hashlib
import json
import os
import re

from services import ai_service, api_settings_service, course_service, pdf_service, question_service

PROMPT_VERSION = "kp-v1"
MAX_KPS_PER_QUESTION = 8
MAX_IMAGES_PER_QUESTION = 2
MAX_IMAGE_BYTES = 1_500_000
LOW_CONFIDENCE_THRESHOLD = 0.6
_MAX_OUTPUT_TOKENS = 600
_TEMPERATURE = 0.1

_SYSTEM_PROMPT = """你是多学科大学课程的期末复习知识点分析助手。请只根据题目实际内容提取知识点，并严格只输出 JSON（不要 Markdown 代码块、不要解释）：
{"knowledge_points":[{"knowledge_point":"知识点名称","importance":"primary","confidence":0.95}]}

规则：
1. 知识点名称简洁、明确，使用学科通用的规范术语，通常 2-20 个字。
2. 只提取题目真正考查的知识点；不要把题型标签（如选择题、计算题、简答题）直接当作知识点，不要复述题干，不要为了填满而强行生成。
3. 同一题可以有多个知识点；importance 只能是 primary（主要知识点）或 secondary（次要知识点）。
4. 同一题中的同义表述尽量合并为更规范、简洁的名称（例如“定积分换元法”可统一为“换元积分法”），但不要错误合并不同概念。
5. 无法确定时降低 confidence（0-1）；没有可靠知识点时返回 {"knowledge_points": []}。
6. 不要引入题目没有涉及的学科知识，不要依赖固定学科分类表。"""


def _normalize_importance(value) -> str:
    return question_service._normalize_importance(value)


def _get_course_name(course_id) -> str:
    course = course_service.get_course(course_id) if course_id else None
    return (course or {}).get("name") or "未知课程"


def _image_fingerprint(q):
    """返回题目裁剪图的稳定指纹（路径 + 文件内容 SHA-256），用于内容变化检测。"""
    images = []
    for reg in question_service.get_question_regions(q):
        crop = reg.get("crop")
        if not crop:
            continue
        abs_path = question_service.get_crop_path(crop)
        if not abs_path or not os.path.isfile(abs_path):
            continue
        try:
            digest = hashlib.sha256()
            with open(abs_path, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    digest.update(chunk)
            images.append({"crop": crop, "sha256": digest.hexdigest()})
        except OSError:
            continue
        if len(images) >= MAX_IMAGES_PER_QUESTION:
            break
    return images


def question_content_hash(q, include_images=False) -> str:
    """计算用于跳过重复 AI 识别的题目内容指纹（包含提示词版本）。"""
    payload = {
        "prompt_version": PROMPT_VERSION,
        "stem": (q.get("stem") or "").strip(),
        "options": question_service.get_question_options(q),
        "question_type": (q.get("question_type") or "").strip(),
    }
    if include_images:
        payload["images"] = _image_fingerprint(q)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _input_limit(settings: dict) -> int:
    try:
        return int((settings or {}).get("max_input_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def _collect_image_data_uris(q) -> list:
    """只读取当前题目的裁剪图（最多 MAX_IMAGES_PER_QUESTION 张，限制单图大小）。"""
    images = []
    for reg in question_service.get_question_regions(q):
        crop = reg.get("crop")
        if not crop:
            continue
        abs_path = question_service.get_crop_path(crop)
        if not abs_path or not os.path.isfile(abs_path):
            continue
        try:
            if os.path.getsize(abs_path) <= 0 or os.path.getsize(abs_path) > MAX_IMAGE_BYTES:
                continue
            with open(abs_path, "rb") as f:
                data = f.read()
        except OSError:
            continue
        images.append("data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"))
        if len(images) >= MAX_IMAGES_PER_QUESTION:
            break
    return images


def build_messages(q, course_name: str, include_images: bool, settings: dict) -> list:
    """构造单题请求消息，并按 max_input_tokens 裁剪题干/选项、控制图片数量。"""
    limit = _input_limit(settings)
    if limit <= 0:
        raise ai_service.AIServiceError(
            "API 设置中的最大输入 Token 数无效，请到左侧「API 设置」重新保存。"
        )

    stem = (q.get("stem") or "").strip()
    options = question_service.get_question_options(q)
    options_text = "\n".join(options) if options else "（无）"
    header = (
        f"课程：{course_name}\n"
        f"题型：{q.get('question_type') or '未知'}\n"
        f"题号：{q.get('question_no') or '（无）'}\n"
    )
    footer = "\n请仅返回 JSON，不要输出解释或 Markdown 代码块。"
    full_body = f"题干：\n{stem}\n选项：\n{options_text}"

    def _make_messages(body: str):
        return [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": header + body + footer},
        ]

    messages = _make_messages(full_body)
    if ai_service.estimate_input_tokens(messages) > limit:
        marker = "\n…（题目内容过长，已截断）"
        lo, hi = 0, len(full_body)
        best_body = None
        while lo <= hi:
            mid = (lo + hi) // 2
            body = full_body[:mid] + (marker if mid < len(full_body) else "")
            candidate = _make_messages(body)
            if ai_service.estimate_input_tokens(candidate) <= limit:
                best_body = body
                lo = mid + 1
            else:
                hi = mid - 1
        if best_body is None:
            raise ai_service.AIServiceError(
                "API 设置中的最大输入 Token 数过小，无法发送知识点识别请求，"
                "请到左侧「API 设置」中调大上限。"
            )
        messages = _make_messages(best_body)

    if include_images:
        images = _collect_image_data_uris(q)
        if images:
            remaining = limit - ai_service.estimate_input_tokens(messages)
            allowed = min(
                len(images),
                MAX_IMAGES_PER_QUESTION,
                max(0, remaining // ai_service.IMAGE_TOKEN_ESTIMATE),
            )
            if allowed > 0:
                parts = [{"type": "text", "text": messages[1]["content"]}]
                for uri in images[:allowed]:
                    parts.append({"type": "image_url", "image_url": {"url": uri}})
                messages[1] = {"role": "user", "content": parts}
                if ai_service.estimate_input_tokens(messages) > limit:
                    # 极端情况下图片消息超出预算：优先保证文本请求不超限。
                    messages[1] = {"role": "user", "content": parts[0]["text"]}
    return messages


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


def parse_knowledge_points(content, question_type=None) -> list:
    """解析并校验 AI 返回的知识点 JSON，去重、过滤题型同名项并限制数量。"""
    data = _extract_json(content)
    if isinstance(data, dict):
        if "knowledge_points" in data:
            items = data["knowledge_points"]
        elif "knowledge_point" in data:
            items = [data]
        else:
            raise ValueError("AI 返回格式不正确：缺少 knowledge_points 列表。")
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("AI 返回格式不正确：知识点结果应为列表。")
    if not isinstance(items, list):
        raise ValueError("AI 返回格式不正确：knowledge_points 应为列表。")

    qtype_key = question_service.normalize_knowledge_point_name(question_type)
    parsed = {}
    for item in items:
        if isinstance(item, str):
            name = item
            imp = question_service.KP_IMPORTANCE_SECONDARY
            conf = 0.5
        elif isinstance(item, dict):
            name = item.get("knowledge_point") or item.get("name")
            imp = _normalize_importance(item.get("importance"))
            try:
                raw_conf = item.get("confidence")
                conf = float(raw_conf) if raw_conf is not None else 0.5
            except (TypeError, ValueError):
                conf = 0.5
            conf = max(0.0, min(1.0, conf))
        else:
            continue
        try:
            clean, key = question_service._validate_kp_name(name)
        except ValueError:
            continue
        if not key or key == qtype_key:
            continue
        if key in parsed:
            prev = parsed[key]
            if imp == question_service.KP_IMPORTANCE_PRIMARY:
                prev["importance"] = question_service.KP_IMPORTANCE_PRIMARY
            prev["confidence"] = max(prev["confidence"], conf)
            continue
        parsed[key] = {
            "knowledge_point": clean,
            "importance": imp,
            "confidence": conf,
        }
    result = list(parsed.values())
    result.sort(
        key=lambda x: (
            0 if x["importance"] == question_service.KP_IMPORTANCE_PRIMARY else 1,
            -x["confidence"],
        )
    )
    return result[:MAX_KPS_PER_QUESTION]


def _save_ai_result(q, points, content_hash, include_images):
    """保存前再次确认题目仍然有效且内容未变化，避免保存过期 AI 结果。"""
    fresh = question_service.get_question(q["id"])
    if fresh is None or not question_service.is_question_analyzable(fresh):
        raise ValueError("题目已不存在或不再有效，未保存本次 AI 结果。")
    if question_content_hash(fresh, include_images) != content_hash:
        raise ValueError("题目内容在识别期间发生变化，未保存本次结果，请重试。")
    return question_service.replace_ai_knowledge_points(
        q["id"], points, content_hash
    )


def identify_pdf_knowledge_points(
    pdf_id,
    *,
    force: bool = False,
    include_images: bool = False,
    progress_callback=None,
) -> dict:
    """批量识别一个 PDF 中“已确认且内容有效”的题目知识点。

    默认跳过已有最新 AI 结果（题目内容哈希一致）的题目；force=True 才强制重识别。
    每道题独立请求、独立保存；失败不影响其他题目且保留已有知识点。
    返回值包含 eligible/success/failed/skipped/excluded/errors 等统计。
    """
    all_questions = question_service.list_questions(pdf_id)
    eligible = question_service.list_questions_for_analysis(pdf_id)
    summary = {
        "eligible": len(eligible),
        "excluded": len(all_questions) - len(eligible),
        "success": 0,
        "failed": 0,
        "skipped": 0,
        "processed": 0,
        "knowledge_point_count": 0,
        "errors": [],
        "model": "",
        "include_images": bool(include_images),
    }
    if not eligible:
        return summary

    settings = api_settings_service.get_settings()
    if not api_settings_service.is_configured(settings):
        raise ai_service.AIServiceError(
            "尚未配置 API，请先到左侧「API 设置」填写并保存 Base URL、API Key 和模型名称。"
        )
    summary["model"] = settings.get("model") or ""
    record = pdf_service.get_pdf_record(pdf_id)
    course_name = _get_course_name(record.get("course_id"))

    total = len(eligible)
    for idx, q in enumerate(eligible, start=1):
        content_hash = question_content_hash(q, include_images)
        status = "skipped"
        if not force and q.get("kp_ai_hash") == content_hash:
            summary["skipped"] += 1
        else:
            try:
                messages = build_messages(q, course_name, include_images, settings)
                content = ai_service.chat_completion(
                    messages,
                    max_tokens=_MAX_OUTPUT_TOKENS,
                    temperature=_TEMPERATURE,
                )
                points = parse_knowledge_points(content, q.get("question_type"))
                _save_ai_result(q, points, content_hash, include_images)
                summary["success"] += 1
                summary["knowledge_point_count"] += len(points)
                status = "success"
            except Exception as exc:  # noqa: BLE001
                summary["failed"] += 1
                status = "failed"
                summary["errors"].append(
                    {
                        "question_id": q["id"],
                        "question_no": q.get("question_no") or "",
                        "error": str(exc),
                    }
                )
        if progress_callback is not None:
            progress_callback(
                {
                    "current": idx,
                    "total": total,
                    "question_id": q["id"],
                    "question_no": q.get("question_no") or "",
                    "status": status,
                    "success": summary["success"],
                    "failed": summary["failed"],
                    "skipped": summary["skipped"],
                }
            )
    summary["processed"] = summary["success"] + summary["failed"]
    return summary
