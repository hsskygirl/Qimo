# -*- coding: utf-8 -*-
"""
AI 教学模块 · JSON 响应结构与校验。

统一外层结构（所有任务一致）：
{"task_type": "...", "course": "...", "topic": "...", "content": {...}, "metadata": {...}}

content 按任务类型分别校验（不同任务字段不同，绝不强制统一字段）。本模块把模型返回的
不可信 JSON 规范化为「前端展示数据」：类型纠偏、缺省补齐、必填校验、空白清理。
校验失败时由编排层决定是否回退为纯文本安全展示，绝不让页面崩溃。
"""
from services.ai_teaching_prompts import TASK_PROMPTS


# 每个任务的 content 字段规范：
#   "str"        -> 字符串
#   "list[str]"  -> 字符串列表
#   "list[dict]" -> 对象列表（fields 定义子字段，均为可选字符串）
#   "dict"       -> 单个对象（fields 定义子字段）
#   required=True 表示该字段为空时视为「结构不完整」（触发回退）
CONTENT_SPECS = {
    "knowledge_explanation": {
        "title": {"type": "str", "required": True},
        "core_concept": {"type": "str"},
        "explanation": {"type": "str", "required": True},
        "key_formulas": {
            "type": "list[dict]",
            "fields": ["name", "latex", "meaning"],
        },
        "examples": {"type": "list[dict]", "fields": ["problem", "solution"]},
        "common_mistakes": {"type": "list[str]"},
        "summary": {"type": "str"},
    },
    "problem_solving": {
        "problem": {"type": "str"},
        "approach": {"type": "str", "required": True},
        "steps": {"type": "list[dict]", "fields": ["title", "content"], "required": True},
        "answer": {"type": "str", "required": True},
        "knowledge_points": {"type": "list[str]"},
        "pitfalls": {"type": "list[str]"},
    },
    "formula_explanation": {
        "formula_name": {"type": "str", "required": True},
        "formula": {"type": "str", "required": True},
        "symbols": {"type": "list[dict]", "fields": ["symbol", "meaning"]},
        "conditions": {"type": "list[str]"},
        "derivation": {"type": "str"},
        "example": {"type": "dict", "fields": ["problem", "solution"]},
    },
    "wrong_answer": {
        "student_answer": {"type": "str"},
        "correct_answer": {"type": "str", "required": True},
        "error_causes": {"type": "list[str]"},
        "correct_solution": {"type": "list[dict]", "fields": ["title", "content"], "required": True},
        "knowledge_gaps": {"type": "list[str]"},
        "practice": {"type": "list[dict]", "fields": ["problem", "hint"]},
    },
    "similar_practice": {
        "original_problem": {"type": "str"},
        "difficulty_level": {"type": "str"},
        "similar_problems": {
            "type": "list[dict]",
            "fields": ["problem", "difficulty", "answer", "approach"],
        },
        "variations": {
            "type": "list[dict]",
            "fields": ["problem", "difficulty", "answer", "approach"],
        },
    },
    "exam_review": {
        "knowledge_points": {
            "type": "list[dict]",
            "fields": ["name", "importance", "remark"],
            "required": True,
        },
        "core_formulas": {"type": "list[dict]", "fields": ["name", "latex"]},
        "common_mistakes": {"type": "list[str]"},
        "typical_questions": {"type": "list[dict]", "fields": ["type", "description"]},
        "practice": {"type": "list[dict]", "fields": ["problem", "hint"]},
        "plan": {"type": "list[dict]", "fields": ["phase", "task", "duration"]},
    },
    "follow_up": {
        "answer": {"type": "str", "required": True},
        "key_points": {"type": "list[str]"},
        "follow_up_suggestions": {"type": "list[str]"},
    },
}

# 举一反三：相似题与变式题至少有一项，否则视为结构不完整
_SPECIAL_RULES = {
    "similar_practice": lambda c: bool(c.get("similar_problems") or c.get("variations")),
}


def _clean_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "\n".join(str(v) for v in value if v is not None)
    return str(value).strip()


def _normalize_field(value, spec):
    ftype = spec.get("type", "str")
    if ftype == "str":
        return _clean_str(value)
    if ftype == "list[str]":
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        out = []
        for item in value if isinstance(value, (list, tuple, set)) else [value]:
            text = _clean_str(item)
            if text:
                out.append(text)
        return out
    if ftype == "list[dict]":
        if value is None:
            return []
        if not isinstance(value, (list, tuple)):
            return []
        fields = spec.get("fields") or []
        out = []
        for item in value:
            if not isinstance(item, dict):
                continue
            obj = {}
            for f in fields:
                obj[f] = _clean_str(item.get(f))
            # 全空对象丢弃，避免渲染空卡片
            if any(obj.values()):
                out.append(obj)
        return out
    if ftype == "dict":
        if not isinstance(value, dict):
            return {}
        fields = spec.get("fields") or []
        obj = {}
        for f in fields:
            obj[f] = _clean_str(value.get(f))
        return obj if any(obj.values()) else {}
    return _clean_str(value)


def normalize_content(task_type, content) -> tuple:
    """规范化 content 字段；返回 (content_dict, errors)。

    errors 非空表示缺少「必填且为空」的关键字段，调用方据此回退为纯文本展示。
    """
    spec = CONTENT_SPECS.get(task_type)
    if spec is None:
        raise ValueError(f"未知的教学任务类型：{task_type}")
    if not isinstance(content, dict):
        content = {}
    normalized = {}
    errors = []
    for key, field_spec in spec.items():
        normalized[key] = _normalize_field(content.get(key), field_spec)
        if field_spec.get("required") and not _field_nonempty(normalized[key]):
            errors.append(f"缺少必要字段 {key}")

    rule = _SPECIAL_RULES.get(task_type)
    if rule is not None and not errors:
        if not rule(normalized):
            errors.append("相似题与变式题均为空")
    return normalized, errors


def _field_nonempty(value) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return value is not None


def normalize_response(task_type, payload: dict) -> tuple:
    """校验并规范化整条 AI 响应；返回 (normalized_dict, errors)。

    顶层结构固定；content 按任务分别规范化。payload 不是 dict 时抛 ValueError。
    """
    if not isinstance(payload, dict):
        raise ValueError("AI 返回顶层不是 JSON 对象。")
    content, errors = normalize_content(task_type, payload.get("content"))
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    notes = metadata.get("notes")
    if not isinstance(notes, list):
        notes = []
    normalized = {
        "task_type": task_type,
        "course": _clean_str(payload.get("course")),
        "topic": _clean_str(payload.get("topic")),
        "content": content,
        "metadata": {
            "subject_type": _clean_str(metadata.get("subject_type")),
            "notes": [_clean_str(n) for n in notes if _clean_str(n)],
        },
    }
    return normalized, errors
