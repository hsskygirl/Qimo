# -*- coding: utf-8 -*-
"""
AI 教学模块 · Mock 模拟模式（与真实 API 模式严格区分）。

职责：
- 为七种教学任务提供结构化的示例数据，覆盖数学公式（行内/独立/分数/积分/求和/极限/
  矩阵/分段函数/多行推导）与分步骤解题展示；
- 模拟「加载 → 成功 / 失败 / 超时 / 坏 JSON 回退」等状态，供无 API 密钥时完整演示；
- 生成函数返回「原始文本」（如同真实模型返回），由编排层统一走解析/校验/回退流程，
  因此 Mock 与真实 API 共用同一条下游链路，不是两条割裂的实现。

诚实约定：Mock 返回的内容是内置示例（可被用户输入替换占位符），并非真实 AI 生成，
页面会以「演示模式」明确标注，绝不冒充已接入真实 AI。
"""
import json
import time

from services.ai_teaching_prompts import PROMPT_VERSION


class MockError(Exception):
    """模拟一次 AI 服务异常（用于演示错误回退与提示，不涉及真实网络）。"""


# 模拟请求的人工延迟（秒）。演示「加载中」状态；测试可传 latency=0 跳过。
MOCK_LATENCY_SECONDS = 0.4

# 演示用触发词（命中后模拟对应异常；不区分大小写）
_FAIL_TRIGGERS = ["模拟失败", "触发错误", "服务异常"]
_TIMEOUT_TRIGGERS = ["模拟超时", "触发超时"]
_BAD_JSON_TRIGGERS = ["坏json", "坏JSON", "触发坏json", "模拟坏json"]

# 各任务在「用户未填主题」时使用的默认主题（数学示例，便于展示公式）
_DEFAULT_TOPICS = {
    "knowledge_explanation": "定积分",
    "problem_solving": "定积分计算",
    "formula_explanation": "牛顿-莱布尼茨公式",
    "wrong_answer": "定积分换元法",
    "similar_practice": "分部积分",
    "exam_review": "一元函数积分学",
    "follow_up": "定积分",
}

_DEFAULT_PROBLEM = "计算定积分 $\\int_{0}^{1} x^2\\,dx$。"


def _substitute(template, mapping):
    """把模板中的 {{KEY}} 占位符替换为值；LaTeX 的单个花括号不受影响。"""
    result = template
    for key, value in mapping.items():
        result = result.replace("{{" + key + "}}", str(value or ""))
    return result


def _subject(course, subject):
    return subject or "理工"


def _scan_question(variables) -> str:
    return " ".join(
        str(variables.get(k) or "")
        for k in ("user_question", "problem_content", "student_answer")
    )


def _check_triggers(variables) -> None:
    """命中「模拟失败/超时」触发词时抛 MockError（演示错误提示）。"""
    text = _scan_question(variables).lower()
    if any(t.lower() in text for t in _TIMEOUT_TRIGGERS):
        raise MockError("（演示）已模拟一次 AI 响应超时：模型响应时间过长，请稍后重试。")
    if any(t.lower() in text for t in _FAIL_TRIGGERS):
        raise MockError("（演示）已模拟一次 AI 服务异常：服务暂时不可用，请稍后重试。")


def _mapping(variables, topic):
    weak = variables.get("weak_points") or []
    return {
        "TOPIC": topic,
        "COURSE": variables.get("course_name") or "高等数学",
        "SUBJECT": variables.get("subject_type") or "理工",
        "QUESTION": variables.get("user_question") or "",
        "PROBLEM": variables.get("problem_content") or _DEFAULT_PROBLEM,
        "STUDENT_ANSWER": variables.get("student_answer") or "（学生未填写原始答案）",
        "CORRECT_ANSWER": variables.get("correct_answer") or "（见下方正确解法）",
        "WEAK": "、".join(weak) if weak else "（未特别指定薄弱点）",
        "EXAM_TYPE": variables.get("exam_type") or "期末考试",
        "TIME": variables.get("available_time") or "考前约 2 周，每天可投入 2 小时",
    }


# ---------------------------------------------------------------------------
# 各任务 Mock 内容模板（含丰富 LaTeX）
# ---------------------------------------------------------------------------
def _mock_knowledge(m) -> dict:
    return {
        "task_type": "knowledge_explanation",
        "course": m["COURSE"],
        "topic": m["TOPIC"],
        "content": {
            "title": m["TOPIC"],
            "core_concept": _substitute(
                r"""「{{TOPIC}}」的核心思想是：把一个连续变化的总量，切成无穷多份微小量，再把它们精确地累加起来。它刻画的是「连续累积」，而不是「瞬时变化」。""",
                m,
            ),
            "explanation": _substitute(
                r"""### 1. 直观理解
把区间 $[a,b]$ 等分成 $n$ 个小段，每段宽 $\Delta x = \frac{b-a}{n}$。在每段里取一个代表点 $\xi_i$，用矩形面积 $f(\xi_i)\Delta x$ 近似该段贡献，再求和：

$$S_n = \sum_{i=1}^{n} f(\xi_i)\,\Delta x$$

当 $n \to \infty$（$\Delta x \to 0$）时，如果这个和的极限存在，就称其为 $f$ 在 $[a,b]$ 上的**定积分**：

$$\int_{a}^{b} f(x)\,dx = \lim_{n\to\infty} \sum_{i=1}^{n} f(\xi_i)\,\Delta x$$

### 2. 几何意义
当 $f(x) \ge 0$ 时，$\int_a^b f(x)\,dx$ 等于曲线 $y=f(x)$、$x$ 轴以及直线 $x=a$、$x=b$ 围成的**曲边梯形的面积**。若 $f(x)$ 有正有负，则积分是「$x$ 轴上方面积 − 下方面积」的代数和。

### 3. 与不定积分的联系
不定积分 $\int f(x)\,dx$ 是「一族原函数」，而定积分是一个**数**。两者由牛顿-莱布尼茨公式连接（见下方关键公式）。

### 4. 可积条件
闭区间上的连续函数一定可积；只有有限个第一类间断点的有界函数也可积。""",
                m,
            ),
            "key_formulas": [
                {
                    "name": "牛顿-莱布尼茨公式",
                    "latex": r"\int_{a}^{b} f(x)\,dx = F(b) - F(a)",
                    "meaning": r"$F(x)$ 是 $f(x)$ 的任一原函数，用两端点原函数之差求定积分",
                },
                {
                    "name": "线性性质",
                    "latex": r"\int_{a}^{b}[\alpha f(x)+\beta g(x)]\,dx = \alpha\int_{a}^{b} f(x)\,dx + \beta\int_{a}^{b} g(x)\,dx",
                    "meaning": r"定积分对函数可加、对数乘可提取",
                },
                {
                    "name": "积分中值定理",
                    "latex": r"\exists\,\xi \in [a,b],\ \int_{a}^{b} f(x)\,dx = f(\xi)(b-a)",
                    "meaning": r"连续函数在区间内某点的值乘以区间长度恰等于积分值",
                },
            ],
            "examples": [
                {
                    "problem": r"计算 $\int_{0}^{1} x^2\,dx$。",
                    "solution": r"""取原函数 $F(x)=\frac{x^3}{3}$，则
$$\int_{0}^{1} x^2\,dx = \left.\frac{x^3}{3}\right|_{0}^{1} = \frac{1^3}{3} - \frac{0^3}{3} = \frac{1}{3}.$$""",
                }
            ],
            "common_mistakes": [
                r"把定积分结果误当成函数：$\int_a^b f(x)\,dx$ 是常数，不是 $x$ 的函数。",
                r"漏掉上下限代入的符号：代入时是 $F(b)-F(a)$，顺序不能反。",
                r"换元时忘记同步改变积分上下限。",
            ],
            "summary": r"""- 定积分 = 无穷求和取极限，结果是**一个数**。
- 求值首选：先找原函数，再用牛顿-莱布尼茨公式 $F(b)-F(a)$。
- 几何意义是曲边梯形的**代数和面积**。""",
        },
        "metadata": {
            "subject_type": m["SUBJECT"],
            "notes": ["演示数据：由 Mock 生成，未调用真实 AI。"],
        },
    }


def _mock_problem(m) -> dict:
    return {
        "task_type": "problem_solving",
        "course": m["COURSE"],
        "topic": m["TOPIC"],
        "content": {
            "problem": m["PROBLEM"],
            "approach": r"""这是幂函数的定积分。基本思路：先求被积函数 $x^2$ 的原函数，再用牛顿-莱布尼茨公式在上下限处作差。突破口是回忆基本积分公式 $\int x^{n}\,dx=\frac{x^{n+1}}{n+1}+C$。""",
            "steps": [
                {
                    "title": "写出基本积分公式",
                    "content": r"对 $n\neq -1$，有 $\int x^{n}\,dx = \frac{x^{n+1}}{n+1}+C$。本题 $n=2$，故原函数为 $F(x)=\frac{x^{3}}{3}$。",
                },
                {
                    "title": "套用牛顿-莱布尼茨公式",
                    "content": r"$$\int_{0}^{1} x^2\,dx = \left.\frac{x^{3}}{3}\right|_{0}^{1}.$$",
                },
                {
                    "title": "代入上下限并作差",
                    "content": r"$$\left.\frac{x^{3}}{3}\right|_{0}^{1} = \frac{1^{3}}{3} - \frac{0^{3}}{3} = \frac{1}{3} - 0 = \frac{1}{3}.$$",
                },
            ],
            "answer": r"$$\int_{0}^{1} x^2\,dx = \frac{1}{3}.$$",
            "knowledge_points": ["幂函数的不定积分", "牛顿-莱布尼茨公式", "定积分的上下限代入"],
            "pitfalls": [
                "代入时是「上限减下限」，方向不要弄反。",
                "常数项 $C$ 在作差时会被抵消，所以定积分求值可以不必写 $C$。",
            ],
        },
        "metadata": {"subject_type": m["SUBJECT"], "notes": ["演示数据：由 Mock 生成，未调用真实 AI。"]},
    }


def _mock_formula(m) -> dict:
    return {
        "task_type": "formula_explanation",
        "course": m["COURSE"],
        "topic": m["TOPIC"],
        "content": {
            "formula_name": m["TOPIC"],
            "formula": r"\int_{a}^{b} f(x)\,dx = F(b) - F(a)",
            "symbols": [
                {"symbol": r"$a, b$", "meaning": "积分的下限与上限（区间 $[a,b]$）"},
                {"symbol": r"$f(x)$", "meaning": "被积函数（通常要求连续或分段连续）"},
                {"symbol": r"$dx$", "meaning": "积分变量为 $x$，表示对 $x$ 累加"},
                {"symbol": r"$F(x)$", "meaning": "$f(x)$ 的一个原函数，即 $F'(x)=f(x)$"},
                {"symbol": r"$F(b)-F(a)$", "meaning": "原函数在上限与下限处取值的差"},
            ],
            "conditions": [
                r"$f(x)$ 在 $[a,b]$ 上连续（或仅有有限个第一类间断点且有界）。",
                r"$F(x)$ 是 $f(x)$ 在 $[a,b]$ 上的一个原函数。",
                "注意：公式求的是定积分的值，前提是被积函数可积。",
            ],
            "derivation": r"""设 $F'(x)=f(x)$。把 $[a,b]$ 作分割 $a=x_0<x_1<\dots<x_n=b$，由微分中值定理，在每段 $[x_{i-1},x_i]$ 上存在 $\xi_i$ 使
$$F(x_i)-F(x_{i-1})=F'(\xi_i)(x_i-x_{i-1})=f(\xi_i)\,\Delta x_i.$$
对 $i$ 求和，左边逐项相消得到
$$\begin{aligned}
F(b)-F(a) &= \sum_{i=1}^{n}\left[F(x_i)-F(x_{i-1})\right] \\
          &= \sum_{i=1}^{n} f(\xi_i)\,\Delta x_i.
\end{aligned}$$
令分割无限加密取极限，右边趋于定积分，于是
$$\int_{a}^{b} f(x)\,dx = F(b)-F(a).$$""",
            "example": {
                "problem": r"用牛顿-莱布尼茨公式计算 $\int_{0}^{\pi} \sin x\,dx$。",
                "solution": r"""$\sin x$ 的一个原函数是 $-\cos x$，于是
$$\int_{0}^{\pi}\sin x\,dx = \left[-\cos x\right]_{0}^{\pi} = -\cos\pi - (-\cos 0) = -(-1)+1 = 2.$$""",
            },
        },
        "metadata": {"subject_type": m["SUBJECT"], "notes": ["演示数据：由 Mock 生成，未调用真实 AI。"]},
    }


def _mock_wrong_answer(m) -> dict:
    return {
        "task_type": "wrong_answer",
        "course": m["COURSE"],
        "topic": m["TOPIC"],
        "content": {
            "student_answer": m["STUDENT_ANSWER"],
            "correct_answer": r"$\int_{0}^{1} 2x\,e^{x^2}\,dx = e - 1.$",
            "error_causes": [
                r"换元时没有同步更新积分上下限：令 $u=x^2$ 后仍沿用 $0$ 到 $1$ 的原上下限。",
                r"把 $2x\,dx$ 误当成 $e^{x^2}$ 的导数而漏写，或对 $du=2x\,dx$ 的对应关系判断错误。",
                r"得到 $e^{u}$ 后代入时算错端点值。",
            ],
            "correct_solution": [
                {
                    "title": "识别结构并设元",
                    "content": r"令 $u = x^2$，则 $du = 2x\,dx$，原积分化为 $\int e^{u}\,du$。",
                },
                {
                    "title": "同步更新上下限",
                    "content": r"""当 $x=0$ 时 $u=0$；当 $x=1$ 时 $u=1$。于是
$$\int_{0}^{1} 2x\,e^{x^2}\,dx = \int_{0}^{1} e^{u}\,du.$$""",
                },
                {
                    "title": "求值",
                    "content": r"$$\int_{0}^{1} e^{u}\,du = \left.e^{u}\right|_{0}^{1} = e^{1} - e^{0} = e - 1.$$",
                },
            ],
            "knowledge_gaps": [
                "换元积分法的「换元必换限」规则",
                "复合函数求导（链式法则）与凑微分",
                "指数函数 $e^u$ 的积分与上下限代入",
            ],
            "practice": [
                {
                    "problem": r"计算 $\int_{0}^{1} x\,e^{x^2}\,dx$。",
                    "hint": r"令 $u=x^2$，注意 $du=2x\,dx$，因此 $x\,dx=\frac12 du$，上下限变为 $0$ 与 $1$。",
                },
                {
                    "problem": r"计算 $\int_{0}^{\frac{\pi}{2}} \sin x \cos x\,dx$。",
                    "hint": r"令 $u=\sin x$，则 $du=\cos x\,dx$，注意更新上下限为 $0$ 与 $1$。",
                },
            ],
        },
        "metadata": {"subject_type": m["SUBJECT"], "notes": ["演示数据：由 Mock 生成，未调用真实 AI。"]},
    }


def _mock_similar(m) -> dict:
    return {
        "task_type": "similar_practice",
        "course": m["COURSE"],
        "topic": m["TOPIC"],
        "content": {
            "original_problem": m["PROBLEM"],
            "difficulty_level": "基础",
            "similar_problems": [
                {
                    "problem": r"计算 $\int_{0}^{1} x^3\,dx$。",
                    "difficulty": "基础",
                    "answer": r"$\frac{1}{4}$",
                    "approach": r"幂函数积分：$\int x^{n}dx=\frac{x^{n+1}}{n+1}$，代入 $0,1$。",
                },
                {
                    "problem": r"计算 $\int_{1}^{2} x^2\,dx$。",
                    "difficulty": "基础",
                    "answer": r"$\frac{7}{3}$",
                    "approach": r"原函数 $\frac{x^3}{3}$，代入上下限 $2$ 与 $1$ 作差。",
                },
            ],
            "variations": [
                {
                    "problem": r"计算 $\int_{0}^{1} (2x^2 + 3x)\,dx$。",
                    "difficulty": "中等",
                    "answer": r"$\frac{13}{6}$",
                    "approach": r"利用线性性质拆成两项，再分别求原函数代入。",
                },
                {
                    "problem": r"求由 $y=x^2$、$x=0$、$x=1$ 与 $x$ 轴围成的曲边梯形面积。",
                    "difficulty": "中等",
                    "answer": r"$\frac{1}{3}$",
                    "approach": r"面积即 $\int_{0}^{1} x^2\,dx$，用牛顿-莱布尼茨公式求值。",
                },
                {
                    "problem": r"计算 $\int_{0}^{2} x^2\,dx$，并把结果解释为几何面积。",
                    "difficulty": "较难",
                    "answer": r"$\frac{8}{3}$",
                    "approach": r"先求原函数再代入；几何上等于 $[0,2]$ 上抛物线下的面积。",
                },
            ],
        },
        "metadata": {"subject_type": m["SUBJECT"], "notes": ["演示数据：由 Mock 生成，未调用真实 AI。"]},
    }


def _mock_exam_review(m) -> dict:
    return {
        "task_type": "exam_review",
        "course": m["COURSE"],
        "topic": m["TOPIC"],
        "content": {
            "knowledge_points": [
                {"name": "不定积分与基本积分公式", "importance": "必考重点", "remark": "熟练幂函数、指数、对数、三角的基本积分公式"},
                {"name": "换元积分法与分部积分法", "importance": "必考重点", "remark": "重点练「换元必换限」与 $u,v$ 的选择"},
                {"name": "牛顿-莱布尼茨公式", "importance": "必考重点", "remark": "定积分求值的核心，注意上下限代入"},
                {"name": "定积分的几何应用（面积）", "importance": "重要", "remark": "会画图、会列式"},
                {"name": "积分中值定理", "importance": "了解", "remark": "理解结论与适用条件即可"},
            ],
            "core_formulas": [
                {"name": "幂函数积分", "latex": r"\int x^{n}\,dx = \frac{x^{n+1}}{n+1}+C\ (n\neq -1)"},
                {"name": "牛顿-莱布尼茨公式", "latex": r"\int_{a}^{b} f(x)\,dx = F(b)-F(a)"},
                {"name": "分部积分", "latex": r"\int u\,dv = uv - \int v\,du"},
            ],
            "common_mistakes": [
                "换元忘记更新上下限",
                "分部积分时 $u$、$dv$ 选反导致越积越复杂",
                "定积分结果误写成含 $x$ 的表达式",
            ],
            "typical_questions": [
                {"type": "计算题", "description": "直接给出被积函数与上下限，考查求原函数与代入"},
                {"type": "换元/分部", "description": "考查方法选择与上下限处理"},
                {"type": "应用题", "description": "用定积分求面积、功等，考查建模与列式"},
            ],
            "practice": [
                {"problem": r"计算 $\int_{0}^{1} (3x^2 - 2x + 1)\,dx$。", "hint": r"逐项求原函数：$x^3 - x^2 + x$，再代入 $0,1$。"},
                {"problem": r"计算 $\int_{0}^{\frac{\pi}{2}} \cos x\,dx$。", "hint": r"$\cos x$ 的原函数是 $\sin x$。"},
            ],
            "plan": [
                {"phase": "基础梳理", "task": "复习基本积分公式与不定积分", "duration": "第 1 天，2 小时"},
                {"phase": "强化刷题", "task": "练换元与分部积分 20 题", "duration": "第 2~3 天，每天 1.5 小时"},
                {"phase": "查漏补缺", "task": "重做错题，整理易错点", "duration": "第 4 天，1 小时"},
                {"phase": "考前冲刺", "task": "限时做定积分综合题 + 面积应用题", "duration": "第 5 天，2 小时"},
            ],
        },
        "metadata": {
            "subject_type": m["SUBJECT"],
            "notes": [
                "演示数据：由 Mock 生成，未调用真实 AI。",
                f"已结合可用时间（{m['TIME']}）给出示例节奏，实际安排请以个人情况为准。",
            ],
        },
    }


def _mock_follow_up(m, history) -> dict:
    n = len([t for t in history or [] if t.get("role") == "assistant"]) if history else 0
    prev = "，接续我们刚才讨论的内容" if n else ""
    return {
        "task_type": "follow_up",
        "course": m["COURSE"],
        "topic": m["TOPIC"],
        "content": {
            "answer": _substitute(
                r"""好的，我接着为你解答{{QUESTION}}。

我们刚刚围绕「{{TOPIC}}」建立了整体框架：它本质是「无穷多个微小量求和取极限」。你现在的追问可以这样理解——先看**定义**，再看它与相关概念（如不定积分/原函数）的联系，最后落到一个**具体例子**：

1. 定义：$\int_{a}^{b} f(x)\,dx = \lim_{n\to\infty}\sum_{i=1}^{n} f(\xi_i)\,\Delta x$。
2. 联系：若 $F'(x)=f(x)$，则 $\int_{a}^{b} f(x)\,dx = F(b)-F(a)$。
3. 例子：$\int_{0}^{1} x^2\,dx = \left.\frac{x^3}{3}\right|_{0}^{1}=\frac{1}{3}$。

如果你是在问某一步「为什么」，请告诉我具体是哪一步，我可以只展开那一处，避免重复已经讲过的部分。""",
                {**m, "QUESTION": m["QUESTION"] or f"关于{prev or '定积分'}的进一步问题"},
            ),
            "key_points": [
                r"定积分是「无穷求和取极限」，结果是数",
                r"求值核心是牛顿-莱布尼茨公式 $F(b)-F(a)$",
                "追问时指出具体步骤，讲解会更精准",
            ],
            "follow_up_suggestions": [
                "「定积分和不定积分到底差在哪里？」",
                "「能不能再给一个不是幂函数的例子？」",
                "「为什么这个积分上限是 1，换成 2 会怎样？」",
            ],
        },
        "metadata": {"subject_type": m["SUBJECT"], "notes": ["演示数据：由 Mock 生成，未调用真实 AI。"]},
    }


_BUILDERS = {
    "knowledge_explanation": _mock_knowledge,
    "problem_solving": _mock_problem,
    "formula_explanation": _mock_formula,
    "wrong_answer": _mock_wrong_answer,
    "similar_practice": _mock_similar,
    "exam_review": _mock_exam_review,
}


def _build_response(task_type, variables, history) -> dict:
    topic = str(variables.get("topic") or "").strip() or _DEFAULT_TOPICS.get(task_type, "知识点")
    m = _mapping(variables, topic)
    if task_type == "follow_up":
        return _mock_follow_up(m, history)
    builder = _BUILDERS.get(task_type)
    if builder is None:
        raise ValueError(f"未知的教学任务类型：{task_type}")
    return builder(m)


def generate(task_type, variables, history=None, *, latency=None) -> str:
    """模拟一次 AI 请求，返回「原始文本」（与真实模型返回形态一致）。

    - 命中触发词时模拟失败/超时/坏 JSON；
    - 否则返回结构化的 JSON 字符串（供编排层解析、校验、渲染）。
    """
    if task_type not in _BUILDERS and task_type != "follow_up":
        raise ValueError(f"未知的教学任务类型：{task_type}")
    delay = MOCK_LATENCY_SECONDS if latency is None else latency
    if delay:
        time.sleep(delay)
    _check_triggers(variables)

    # 命中「坏 JSON」触发词：返回一段无法解析为 JSON 的文本，验证回退链路
    text = _scan_question(variables).lower()
    if any(t.lower() in text for t in _BAD_JSON_TRIGGERS):
        return "很抱歉，本次模型输出出现了异常：这是一段（模拟的）无法解析为 JSON 的坏输出。"

    response = _build_response(task_type, variables, history)
    return json.dumps(response, ensure_ascii=False)
