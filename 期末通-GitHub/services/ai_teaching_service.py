# -*- coding: utf-8 -*-
"""
AI 教学模块 · 编排层（统一调用流程）。

流程（Mock 与真实 API 共用同一套下游）：
用户提交 → 组装历史上下文 → 调用（Mock 生成 / 真实 API）→ 接收原始文本
→ 提取并解析 JSON → 结构校验 → 规范化展示数据 → 落库（用户消息 + 助教消息）
→ 校验失败时安全回退为纯文本展示。

本模块只做编排；提示词、校验规则、上下文、Mock 数据分别在各模块中，避免耦合。
"""
import json
import re

from services import (
    ai_service,
    ai_teaching_context as ctx,
    ai_teaching_mock,
    ai_teaching_prompts as prompts,
    ai_teaching_schemas as schemas,
    api_settings_service,
    course_service,
)

AI_MAX_OUTPUT_TOKENS = 2048
AI_TEMPERATURE = 0.3
AI_TIMEOUT = (10, 180)


def extract_json(text) -> dict:
    """从模型输出中提取合法 JSON（容忍 ```json 围栏与前后杂质）。"""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("AI 未返回内容。")
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.IGNORECASE)
        t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for idx, ch in enumerate(t):
            if ch in "[{":
                try:
                    obj, _ = decoder.raw_decode(t[idx:])
                    return obj
                except json.JSONDecodeError:
                    continue
        raise ValueError("AI 返回内容不是有效 JSON。")


def _build_real_messages(task_type, variables, history, settings) -> list:
    """按 max_input_tokens 组装真实 API 的 system + user 消息。"""
    limit = int((settings or {}).get("max_input_tokens") or 0)
    if limit <= 0:
        raise ai_service.AIServiceError(
            "API 设置中的最大输入 Token 数无效，请到「我的课程 → API 设置」重新保存。"
        )
    payload_vars = dict(variables)
    payload_vars["conversation_history"] = history
    payload = prompts.build_payload(payload_vars)
    messages = [
        {"role": "system", "content": prompts.build_system_prompt(task_type)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, sort_keys=True)},
    ]
    estimated = ai_service.estimate_input_tokens(messages)
    if estimated > limit:
        raise ai_service.AIServiceError(
            f"本次请求预计输入约 {estimated} tokens，超过已设置的最大输入 Token 数（{limit}）。"
            "请精简输入，或到「我的课程 → API 设置」调大上限。"
        )
    return messages


def _call_ai(task_type, variables, history, mode) -> str:
    """返回模型/模拟生成的原始文本；失败抛异常（中文提示，不含密钥）。"""
    if mode == ctx.MODE_MOCK:
        return ai_teaching_mock.generate(task_type, variables, history)
    if mode == ctx.MODE_REAL:
        settings = api_settings_service.get_settings()
        if not api_settings_service.is_configured(settings):
            raise ai_service.AIServiceError(
                "尚未配置 API，无法使用真实 AI。请到「我的课程 → API 设置」填写并保存后重试，"
                "或切换回「演示模式」。"
            )
        messages = _build_real_messages(task_type, variables, history, settings)
        return ai_service.chat_completion(
            messages,
            max_tokens=AI_MAX_OUTPUT_TOKENS,
            temperature=AI_TEMPERATURE,
            timeout=AI_TIMEOUT,
        )
    raise ValueError(f"未知的运行模式：{mode}")


def _parse_and_validate(task_type, raw_text) -> tuple:
    """解析并校验；返回 (status, content_or_None, error_or_None)。"""
    payload = extract_json(raw_text)
    normalized, errors = schemas.normalize_response(task_type, payload)
    if errors:
        return "fallback", None, "结构校验未通过：" + "；".join(errors)
    return "success", normalized, None


def run(session_id, course_id, task_type, variables, mode) -> dict:
    """执行一次教学请求并落库，返回结果描述（供 UI 展示提示）。

    结果字段：ok / status / error / assistant_message / warnings。
    """
    if course_service.get_course(course_id) is None:
        return {"ok": False, "status": "error", "error": "课程不存在或已被删除。"}
    if prompts.task_meta(task_type) is None:
        return {"ok": False, "status": "error", "error": f"未知的教学任务类型：{task_type}"}

    meta = prompts.task_meta(task_type)
    user_input = dict(variables or {})
    user_input["task_label"] = meta["label"]
    user_input["task_type"] = task_type

    # 1. 组装「本轮之前」的历史（本轮用户输入通过 variables 传递，不重复计入历史）
    history = ctx.build_history(session_id, course_id)

    # 2. 持久化用户消息
    try:
        ctx.append_message(
            session_id,
            course_id,
            role="user",
            task_type=task_type,
            user_input=user_input,
            mode=mode,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "error", "error": f"保存提问失败：{exc}"}

    # 3. 调用 AI / Mock
    try:
        raw_text = _call_ai(task_type, variables, history, mode)
    except Exception as exc:  # noqa: BLE001
        error = str(exc) or "AI 调用失败，请稍后重试。"
        ctx.append_message(
            session_id,
            course_id,
            role="assistant",
            task_type=task_type,
            status="error",
            error_message=error,
            mode=mode,
        )
        return {"ok": False, "status": "error", "error": error}

    # 4. 解析 + 校验（失败则回退为纯文本）
    try:
        status, content, parse_error = _parse_and_validate(task_type, raw_text)
    except ValueError as exc:
        status, content, parse_error = "fallback", None, str(exc)

    assistant = ctx.append_message(
        session_id,
        course_id,
        role="assistant",
        task_type=task_type,
        content=content,
        raw_text=raw_text,
        status=status,
        error_message=parse_error,
        mode=mode,
    )

    result = {"ok": status != "error", "status": status, "assistant_message": assistant}
    if status == "fallback":
        result["warnings"] = [parse_error or "模型返回无法解析为结构化内容，已按纯文本展示。"]
        result["error"] = None
    elif status == "success":
        result["warnings"] = []
    return result
