# -*- coding: utf-8 -*-
"""
题目拆分与结构化服务
基于已完成的 OCR 逐行结果，用本地规则把试卷拆成一道道题目。

原则：
- 规则能确定的字段才写入；无法确定的字段留空或标记待复核，不编造内容；
- OCR 文字仅作为辅助，公式与示意图通过裁剪原图区域保留；
- 重新拆题先在内存生成完整新题，再在单个事务中替换；存在已确认题目时
  必须由用户显式确认，失败自动回滚并保留旧题、知识点与裁剪图。
"""
import json
import os
import re
import shutil
import time
import unicodedata
import uuid

from PIL import Image

import config
from database import get_connection
from services import pdf_service

# 常见题型（仅作下拉参考，可自定义扩展，不依赖固定枚举）
QUESTION_TYPES = [
    "未知",
    "选择题",
    "填空题",
    "判断题",
    "计算题",
    "简答题",
    "论述题",
    "证明题",
    "名词解释",
    "案例分析题",
    "阅读理解",
    "翻译",
    "写作",
    "综合题",
    "辨析题",
]

# 题目状态
STATUS_DRAFT = "draft"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_CONFIRMED = "confirmed"

# 内容有效性（与复核状态分离）：valid 表示内容有效；cleared 表示已清空/无正文
CONTENT_STATUS_VALID = "valid"
CONTENT_STATUS_CLEARED = "cleared"

# 知识点来源与重要程度
KP_SOURCE_MANUAL = "manual"
KP_SOURCE_AI = "ai"
KP_IMPORTANCE_PRIMARY = "primary"
KP_IMPORTANCE_SECONDARY = "secondary"

# 单行置信度低于此值时，整题标记为待复核（多为公式/图片区域的 OCR 噪声）
REVIEW_LINE_CONFIDENCE = 0.75


class SplitConfirmationRequired(Exception):
    """存在已确认题目时，重新拆分必须获得用户明确确认。"""

    def __init__(self, confirmed_count: int, total_count: int):
        self.confirmed_count = int(confirmed_count)
        self.total_count = int(total_count)
        super().__init__(
            f"该试卷存在 {self.confirmed_count} 道已确认题目（共 {self.total_count} 道旧题）。"
            "重新拆分将替换全部旧题，必须由用户明确确认后才能继续。"
        )

_TYPE_KEYWORDS = [
    ("选择题", ["选择", "单选", "多选"]),
    ("填空题", ["填空", "完形填空"]),
    ("判断题", ["判断", "是非", "正误"]),
    ("计算题", ["计算"]),
    ("简答题", ["简答", "问答", "简述"]),
    ("论述题", ["论述", "评述"]),
    ("证明题", ["证明"]),
    ("名词解释", ["名词解释", "解释"]),
    ("案例分析题", ["案例", "材料分析", "案例分析"]),
    ("阅读理解", ["阅读理解", "阅读"]),
    ("翻译", ["翻译", "英译汉", "汉译英"]),
    ("写作", ["写作", "作文"]),
    ("综合题", ["综合"]),
    ("辨析题", ["辨析"]),
]

_SECTION_RE = re.compile(r"^\s*([一二三四五六七八九十百]+)\s*[、．.]\s*(.+)$")
_QUESTION_START_RE = re.compile(r"^\s*(\d+)\s*[.．、]\s*")
_QUESTION_START_DI_RE = re.compile(r"^\s*第\s*(\d+)\s*题\s*[.．、:：]?\s*")
_OPTION_RE = re.compile(r"^\s*[（(]\s*([A-D])\s*[）)]\s*(.*)$")
_OPTION_PLAIN_RE = re.compile(r"^\s*([A-D])\s*[.．、:：]\s*(.*)$")
_SCORE_LINE_RE = re.compile(r"^\s*[（(【[]?\s*(\d+(?:\.\d+)?)\s*分\s*[）)】]]?\s*$")
_PER_QUESTION_SCORE_RE = re.compile(r"每(?:小)?题\s*(\d+(?:\.\d+)?)\s*分")
_YEAR_WITH_NIAN_RE = re.compile(r"(19\d{2}|20\d{2})\s*年")
_YEAR_RANGE_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?=\s*[—\-~至/])")
_INSTRUCTION_RE = re.compile(r"[（(]?请[将把]答案[涂填写在]在?答题卡(?:上|位置|处)?[）)]?")

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

_IGNORE_PATTERNS = [
    re.compile(r"^第\s*\d+\s*页"),
    re.compile(r"^共\s*\d+\s*页"),
    re.compile(r"^(座位号|姓名|学号|年级|专业|封|线)$"),
    re.compile(r"^(教学班号|课程号|考试时间|适用专业|考试方式)"),
    re.compile(r"^\d+\s*[、.]\s*(闭卷|开卷)"),
    re.compile(r"^(闭卷|开卷)"),
    re.compile(r"^[（(]?请将答案涂在答题卡上[）)]?$"),
    # 页眉/页脚里的“XX大学/学院/学校（试卷）”这类与课程无关的运行标题
    re.compile(r"^[^《（(：:，,。；;、\s]{2,20}(大学|学院|学校)\s*(试卷)?$"),
]


def _find_section_type(text: str):
    """返回 (规范题型, 命中的关键词, 关键词起始位置)；未命中返回 (None, None, None)。"""
    for t, kws in _TYPE_KEYWORDS:
        for kw in kws:
            idx = text.find(kw)
            if idx != -1:
                return t, kw, idx
    return None, None, None


def _chinese_numeral_to_int(s: str):
    """把中文序号（一到九、十、十一到十九、二十等）转成整数，无法转换返回 None。"""
    s = (s or "").strip()
    if s in _CN_DIGITS:
        return _CN_DIGITS[s]
    if s == "十":
        return 10
    if len(s) == 2 and s[0] == "十" and s[1] in _CN_DIGITS:
        return 10 + _CN_DIGITS[s[1]]
    if len(s) == 2 and s[0] in _CN_DIGITS and s[1] == "十":
        return _CN_DIGITS[s[0]] * 10
    return None


def _is_ignorable(text: str) -> bool:
    for pat in _IGNORE_PATTERNS:
        if pat.search(text):
            return True
    return False


def _match_question_start(text: str):
    for re_ in (_QUESTION_START_RE, _QUESTION_START_DI_RE):
        m = re_.match(text)
        if m:
            return m
    return None


def _strip_question_prefix(text: str) -> str:
    m = _match_question_start(text)
    return text[m.end():].strip() if m else text


def _match_option(text: str):
    m = _OPTION_RE.match(text) or _OPTION_PLAIN_RE.match(text)
    if not m:
        return None
    label = m.group(1)
    rest = m.group(2).strip()
    return f"{label}. {rest}" if rest else f"{label}."


def _match_score_line(text: str):
    m = _SCORE_LINE_RE.match(text)
    if not m:
        return None
    return m.group(1)


def _strip_section_type(rest: str, kw: str, idx: int) -> str:
    """去掉章节标题里的题型词，返回其后的分值与题干（去掉前缀“单项/多项”等）。"""
    head = rest[:idx]
    tail = rest[idx + len(kw):]
    tail = re.sub(r"^题", "", tail)
    remainder = (head + tail) if head.strip() else tail
    remainder = re.sub(r"^(单项|多项|不定项)", "", remainder)
    return remainder.lstrip("、．.，,：: ")


def _strip_instruction(s: str) -> str:
    return _INSTRUCTION_RE.sub("", s).strip()


def _looks_like_score_only(s: str) -> bool:
    """判断某段文字是否只是分值说明（如“（共40分）”“（每题2分，共12分）”）。"""
    if not s:
        return True
    if len(s) > 40:
        return False
    stripped = re.sub(r"[（()）【】\[\]共每小大题分\d.，,、。\s]", "", s)
    return stripped == ""


def _extract_leading_score(s: str):
    """从开头提取“（X分）”，返回 (分值, 剩余文字)。"""
    m = re.match(r"^\s*[（(【[]?\s*(\d+(?:\.\d+)?)\s*分\s*[）)】]]?\s*(.*)$", s)
    if m:
        return m.group(1), m.group(2).strip()
    return None, s


def _bbox(points):
    if not points or len(points) < 3:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def _detect_year(units):
    # 优先“20xx年”这类带“年”的明确年份
    for u in units:
        m = _YEAR_WITH_NIAN_RE.search(u["text"])
        if m:
            y = int(m.group(1))
            if 1990 <= y <= 2035:
                return str(y)
    # 其次“20xx—20xx”学年区间（避免匹配到课程号等长数字里的片段）
    for u in units:
        m = _YEAR_RANGE_RE.search(u["text"])
        if m:
            y = int(m.group(1))
            if 1990 <= y <= 2035:
                return str(y)
    return ""


def _detect_paper_name(units, record):
    # 优先书名号中的标题
    for u in units:
        m = re.search(r"《(.+?)》", u["text"])
        if m:
            return "《" + m.group(1) + "》"
    for u in units:
        if "考试试卷" in u["text"]:
            return u["text"][:40]
    return record.get("original_name", "")


def _load_units(pdf_id):
    pages = pdf_service.list_pages(pdf_id)
    page_map = {}
    units = []
    for page in pages:
        page_map[page["page_no"]] = page
        if page["ocr_status"] not in (pdf_service.STATUS_DONE, pdf_service.STATUS_REVIEW):
            continue
        for line in pdf_service.list_page_lines(page["id"]):
            try:
                box = json.loads(line["box_json"] or "[]")
            except Exception:
                box = []
            bbox = _bbox(box)
            if bbox is None:
                continue
            units.append(
                {
                    "page_no": page["page_no"],
                    "page_status": page["ocr_status"],
                    "text": (line["text"] or "").strip(),
                    "bbox": bbox,
                    "confidence": line["confidence"],
                }
            )
    units.sort(key=lambda u: (u["page_no"], u["bbox"][1], u["bbox"][0]))
    return units, page_map


def _new_question(record, paper_name, year, num, qtype, default_score):
    return {
        "question_no": num or "",
        "question_type": qtype or "",
        "stem_parts": [],
        "options": [],
        "score": default_score or None,
        "units": [],
        "year": year,
        "paper_name": paper_name,
    }


def _union_bbox(boxes):
    if not boxes:
        return None
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[2] for b in boxes)
    y1 = max(b[3] for b in boxes)
    return [x0, y0, x1, y1]


def _crop(page_img_abs, box, out_abs, pad=12):
    try:
        img = Image.open(page_img_abs)
        w, h = img.size
        x0 = max(0, int(box[0]) - pad)
        y0 = max(0, int(box[1]) - pad)
        x1 = min(w, int(box[2]) + pad)
        y1 = min(h, int(box[3]) + pad)
        if x1 <= x0 or y1 <= y0:
            return False
        img.convert("RGB").crop((x0, y0, x1, y1)).save(out_abs, "JPEG", quality=90)
        return True
    except Exception:
        return False


def _insert_question(conn, pdf_id, course_id, q, page_start, page_end):
    """在当前事务内插入一道题，返回新题 ID（不提交）。"""
    cur = conn.execute(
        """
        INSERT INTO questions
            (course_id, pdf_id, paper_name, year, question_no, question_type,
             stem, options_json, score, page_start, page_end, image_region_json,
             status, content_status, needs_review, parent_id, confidence, order_index)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            course_id,
            pdf_id,
            q["paper_name"],
            q["year"],
            q["question_no"],
            q["question_type"],
            q["stem"],
            q["options_json"],
            q["score"],
            page_start,
            page_end,
            q["image_region_json"],
            q["status"],
            CONTENT_STATUS_VALID,
            q["needs_review"],
            q.get("parent_id"),
            q.get("confidence"),
            q["order_index"],
        ),
    )
    return cur.lastrowid


def _prepare_question(q):
    """补齐题目字段（只处理内存数据，不写数据库）。"""
    # 题型兜底：有选项且未知 -> 选择题
    if not q["question_type"] and q["options"]:
        q["question_type"] = "选择题"
    if not q["question_type"]:
        q["question_type"] = "未知"

    q["stem"] = "\n".join(q["stem_parts"]).strip()
    q["options_json"] = json.dumps(q["options"], ensure_ascii=False)

    page_nos = [u["page_no"] for u in q["units"]]
    q["page_start"] = min(page_nos)
    q["page_end"] = max(page_nos)

    # 是否需要人工复核
    has_low_conf = any(
        (u["confidence"] or 0) < REVIEW_LINE_CONFIDENCE for u in q["units"]
    )
    has_problem_page = any(
        u["page_status"] != pdf_service.STATUS_DONE for u in q["units"]
    )
    needs_review = bool(
        not q["question_no"] or q["question_type"] == "未知" or has_low_conf or has_problem_page
    )
    q["needs_review"] = needs_review
    q["status"] = STATUS_NEEDS_REVIEW if needs_review else STATUS_DRAFT
    q["image_region_json"] = "[]"

    confs = [u["confidence"] for u in q["units"] if u["confidence"] is not None]
    q["confidence"] = round(sum(confs) / len(confs), 4) if confs else None


def _finalize_question(conn, pdf_id, course_id, q, page_map, order_index, crop_dir_rel):
    """在调用方事务内插入题目并裁剪原题图片；不提交事务。"""
    q["order_index"] = order_index
    _prepare_question(q)

    qid = _insert_question(conn, pdf_id, course_id, q, q["page_start"], q["page_end"])

    # 裁剪并保存原题图片区域（输出到本次拆分的独立目录，失败时可整体清理）
    regions = []
    by_page = {}
    for u in q["units"]:
        by_page.setdefault(u["page_no"], []).append(u)
    idx = 0
    for page_no, us in by_page.items():
        box = _union_bbox([u["bbox"] for u in us])
        page = page_map.get(page_no)
        if page is None or box is None:
            continue
        page_img = pdf_service.get_page_image_path(page)
        out_rel = f"{crop_dir_rel}/{qid}_{idx}.jpg"
        out_abs = os.path.join(config.DATA_DIR, out_rel)
        os.makedirs(os.path.dirname(out_abs), exist_ok=True)
        ok = _crop(page_img, box, out_abs)
        regions.append(
            {
                "page_no": page_no,
                "box": [round(float(x), 1) for x in box],
                "crop": out_rel if ok else None,
            }
        )
        idx += 1
    q["image_region_json"] = json.dumps(regions, ensure_ascii=False)
    conn.execute(
        "UPDATE questions SET image_region_json = ? WHERE id = ?",
        (q["image_region_json"], qid),
    )
    return qid


def _collect_questions(units, record, paper_name, year):
    """按现有本地规则把 OCR 行拆成内存中的题目列表（不写数据库）。"""
    questions = []
    current = None
    current_type = None
    default_score = None

    for unit in units:
        text = unit["text"]

        if _is_ignorable(text):
            continue

        # 章节标题（如“二、计算题（4分）一个电子…”）
        sec = _SECTION_RE.match(text)
        if sec:
            chinese_numeral = sec.group(1)
            rest = sec.group(2)
            sec_type, kw, kw_idx = _find_section_type(rest)
            if sec_type:
                if current is not None:
                    questions.append(current)
                    current = None
                current_type = sec_type

                remainder = _strip_section_type(rest, kw, kw_idx).strip()
                remainder = _strip_instruction(remainder)
                ps = _PER_QUESTION_SCORE_RE.search(remainder)
                if ps:
                    default_score = ps.group(1)

                stem_candidate = remainder
                if _looks_like_score_only(remainder):
                    stem_candidate = ""
                    score, _ = _extract_leading_score(remainder)
                    if score:
                        default_score = score
                else:
                    score, stem_candidate = _extract_leading_score(remainder)
                    if score:
                        default_score = score

                if stem_candidate:
                    num = _chinese_numeral_to_int(chinese_numeral)
                    current = _new_question(
                        record,
                        paper_name,
                        year,
                        str(num) if num else "",
                        current_type,
                        default_score,
                    )
                    current["units"].append(unit)
                    current["stem_parts"].append(stem_candidate)
                continue

        # 题号起始
        m = _match_question_start(text)
        if m is not None:
            if current is not None:
                questions.append(current)
            current = _new_question(
                record, paper_name, year, m.group(1), current_type, default_score
            )
            current["units"].append(unit)
            current["stem_parts"].append(_strip_question_prefix(text))
            continue

        if current is None:
            continue

        # 选项行
        opt = _match_option(text)
        if opt is not None:
            current["options"].append(opt)
            current["units"].append(unit)
            continue

        # 整行分值
        sc = _match_score_line(text)
        if sc is not None and current["score"] is None:
            current["score"] = sc
            current["units"].append(unit)
            continue

        # 过滤孤立短噪声行（如 OCR 出的“01”“a”）
        if len(text) <= 2 and not re.search(r"[\u4e00-\u9fa5]", text):
            continue

        current["units"].append(unit)
        current["stem_parts"].append(text)

    if current is not None:
        questions.append(current)
    return questions


def split_pdf(pdf_id, progress_callback=None, allow_replace_confirmed=False) -> dict:
    """把已 OCR 的试卷拆成题目（安全替换机制）。

    流程：
    1. 先只读 OCR 并在内存中生成完整的新题目集合；
    2. 在单个 SQLite 事务中读取并快照旧题、删除旧题、插入全部新题；
    3. 新题裁剪图写入本 PDF 下的新隔离目录，旧裁剪图不删除；
    4. 任一步失败：数据库回滚 + 删除本次新建的临时目录，旧题完整保留；
    5. 成功后写入 question_resplit_runs，记录旧题 ID/新题 ID 与旧题快照。

    若存在 confirmed 题目且 allow_replace_confirmed 不为 True，则抛出
    SplitConfirmationRequired，不修改任何数据（需 UI 二次确认后显式传入）。
    """
    record = pdf_service.get_pdf_record(pdf_id)
    units, page_map = _load_units(pdf_id)
    if not units:
        raise ValueError("该 PDF 还没有可用的 OCR 文字，请先完成识别。")

    year = _detect_year(units)
    paper_name = _detect_paper_name(units, record)
    questions = _collect_questions(units, record, paper_name, year)

    conn = get_connection()
    staging_abs = None
    try:
        conn.execute("BEGIN IMMEDIATE")

        existing = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM questions WHERE pdf_id = ? ORDER BY order_index ASC, id ASC",
                (pdf_id,),
            ).fetchall()
        ]
        confirmed = [q for q in existing if q["status"] == STATUS_CONFIRMED]
        if confirmed and not allow_replace_confirmed:
            raise SplitConfirmationRequired(len(confirmed), len(existing))
        if not questions and existing:
            raise ValueError("重新拆分未生成任何新题目，已保留原题目。")

        old_ids = [q["id"] for q in existing]
        old_snapshot = []
        replaced_knowledge_points = 0
        for old_q in existing:
            kps = [
                dict(row)
                for row in conn.execute(
                    "SELECT knowledge_point, source, confidence, importance, verified, created_at "
                    "FROM question_knowledge_points "
                    "WHERE question_id = ? ORDER BY id ASC",
                    (old_q["id"],),
                ).fetchall()
            ]
            replaced_knowledge_points += len(kps)
            old_snapshot.append({"question": old_q, "knowledge_points": kps})

        # 旧题目只在当前事务内删除；提交前失败可完整回滚。
        # 题目裁剪图不删除（旧图保留用于恢复），原始 PDF/OCR 数据完全不动。
        conn.execute("DELETE FROM questions WHERE pdf_id = ?", (pdf_id,))

        run_dir = f"resplit_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        crop_dir_rel = f"question_images/{pdf_id}/{run_dir}"
        staging_abs = os.path.join(config.DATA_DIR, crop_dir_rel)
        os.makedirs(staging_abs, exist_ok=True)

        summary = {"count": 0, "needs_review": 0, "types": {}}
        new_ids = []
        for idx, q in enumerate(questions, start=1):
            qid = _finalize_question(
                conn, pdf_id, record["course_id"], q, page_map, idx, crop_dir_rel
            )
            new_ids.append(qid)
            summary["count"] += 1
            if q["needs_review"]:
                summary["needs_review"] += 1
            t = q["question_type"] or "未知"
            summary["types"][t] = summary["types"].get(t, 0) + 1
            if progress_callback is not None:
                progress_callback({"current": idx, "total": len(questions)})

        cur = conn.execute(
            """
            INSERT INTO question_resplit_runs
                (course_id, pdf_id, replaced_count, replaced_confirmed_count, new_count,
                 replaced_question_ids_json, new_question_ids_json, old_snapshot_json,
                 confirmed_replacement)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["course_id"],
                pdf_id,
                len(existing),
                len(confirmed),
                len(new_ids),
                json.dumps(old_ids, ensure_ascii=False),
                json.dumps(new_ids, ensure_ascii=False),
                json.dumps(old_snapshot, ensure_ascii=False),
                1 if (confirmed and allow_replace_confirmed) else 0,
            ),
        )
        run_id = cur.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        if staging_abs is not None:
            shutil.rmtree(staging_abs, ignore_errors=True)
        raise
    finally:
        conn.close()

    summary.update(
        {
            "replaced_count": len(existing),
            "replaced_confirmed": len(confirmed),
            "replaced_knowledge_points": replaced_knowledge_points,
            "replaced_question_ids": old_ids,
            "new_question_ids": new_ids,
            "run_id": run_id,
            "confirmed_replacement": bool(confirmed and allow_replace_confirmed),
            "crop_dir": crop_dir_rel,
        }
    )
    return summary


def list_questions(pdf_id) -> list:
    """返回某试卷的题目（按拆分顺序）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM questions WHERE pdf_id = ? ORDER BY order_index ASC, id ASC",
            (pdf_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_question(qid):
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_question_regions(q) -> list:
    try:
        return json.loads(q.get("image_region_json") or "[]")
    except Exception:
        return []


def get_question_options(q) -> list:
    try:
        return json.loads(q.get("options_json") or "[]")
    except Exception:
        return []


def get_crop_path(rel: str):
    if not rel:
        return None
    return os.path.join(config.DATA_DIR, rel)


def update_question(qid, question_no=None, question_type=None, stem=None, score=None, status=None) -> dict:
    """人工修改题号、题型、题干、分值或状态。"""
    q = get_question(qid)
    if q is None:
        raise ValueError("题目不存在。")

    new_no = q["question_no"] if question_no is None else (question_no or "").strip()
    new_type = q["question_type"] if question_type is None else (question_type or "未知")
    new_stem = q["stem"] if stem is None else stem
    new_score = q["score"] if score is None else ((score or "").strip() or None)
    new_status = q["status"] if status is None else status
    needs_review = 1 if new_status == STATUS_NEEDS_REVIEW else 0
    # 内容有效性：题干有实际文字才视为有效内容；清空/空白题干记为 cleared。
    new_content_status = (
        CONTENT_STATUS_VALID if (new_stem or "").strip() else CONTENT_STATUS_CLEARED
    )

    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE questions
            SET question_no = ?, question_type = ?, stem = ?, score = ?,
                status = ?, content_status = ?, needs_review = ?,
                updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (
                new_no,
                new_type,
                new_stem,
                new_score,
                new_status,
                new_content_status,
                needs_review,
                qid,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_question(qid)


def normalize_knowledge_point_name(name) -> str:
    """知识点去重用的规范化键：统一全角/大小写/空白并去掉首尾标点。"""
    text = unicodedata.normalize("NFKC", str(name or "")).strip().lower()
    text = re.sub(r"\s+", "", text)
    return text.strip("。.;；,，、:：!！?？\"'“”‘’（）()[]【】")


def _clean_knowledge_point_name(name) -> str:
    """展示用名称：仅清理首尾空白、首尾标点，不改动术语本身。"""
    text = unicodedata.normalize("NFKC", str(name or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip("。.;；,，、:：!！?？\"'“”‘’（）()[]【】")


def _normalize_importance(value) -> str:
    text = str(value or "").strip().lower()
    if text in ("primary", "主要", "主要知识点", "核心", "main"):
        return KP_IMPORTANCE_PRIMARY
    return KP_IMPORTANCE_SECONDARY


def _row_to_knowledge_point(row) -> dict:
    data = dict(row)
    data["confidence"] = (
        float(data["confidence"]) if data.get("confidence") is not None else None
    )
    data["verified"] = bool(data.get("verified"))
    data["importance"] = _normalize_importance(data.get("importance"))
    data["source"] = data.get("source") or KP_SOURCE_MANUAL
    return data


_KP_SELECT = (
    "SELECT id, question_id, knowledge_point, source, confidence, importance, "
    "verified, created_at FROM question_knowledge_points"
)


def get_knowledge_points(qid) -> list:
    """返回某题的知识点列表（主要知识点在前，同一重要程度按创建顺序）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            _KP_SELECT
            + " WHERE question_id = ? "
            "ORDER BY CASE importance WHEN 'primary' THEN 0 ELSE 1 END, id ASC",
            (qid,),
        ).fetchall()
        return [_row_to_knowledge_point(r) for r in rows]
    finally:
        conn.close()


def get_knowledge_point(kp_id):
    conn = get_connection()
    try:
        row = conn.execute(_KP_SELECT + " WHERE id = ?", (kp_id,)).fetchone()
        return _row_to_knowledge_point(row) if row else None
    finally:
        conn.close()


def _validate_kp_name(name):
    clean = _clean_knowledge_point_name(name)
    if not clean:
        raise ValueError("知识点名称不能为空。")
    if len(clean) > 80:
        raise ValueError("知识点名称过长（最多 80 个字符）。")
    return clean, normalize_knowledge_point_name(clean)


def add_manual_knowledge_point(qid, name, importance=KP_IMPORTANCE_SECONDARY) -> dict:
    """人工新增知识点；同名条目（无论 AI 还是人工）原地转为人工知识点。"""
    clean, key = _validate_kp_name(name)
    imp = _normalize_importance(importance)
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM questions WHERE id = ?", (qid,)).fetchone() is None:
            raise ValueError("题目不存在。")
        rows = conn.execute(
            "SELECT * FROM question_knowledge_points WHERE question_id = ? ORDER BY id ASC",
            (qid,),
        ).fetchall()
        match = next(
            (
                r
                for r in rows
                if normalize_knowledge_point_name(r["knowledge_point"]) == key
            ),
            None,
        )
        if match is not None:
            conn.execute(
                "UPDATE question_knowledge_points SET knowledge_point = ?, source = 'manual', "
                "confidence = NULL, importance = ?, verified = 1 WHERE id = ?",
                (clean, imp, match["id"]),
            )
            kp_id = match["id"]
        else:
            cur = conn.execute(
                "INSERT INTO question_knowledge_points "
                "(question_id, knowledge_point, source, confidence, importance, verified) "
                "VALUES (?, ?, 'manual', NULL, ?, 1)",
                (qid, clean, imp),
            )
            kp_id = cur.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_knowledge_point(kp_id)


def update_knowledge_point(kp_id, knowledge_point, importance=None) -> dict:
    """人工修改知识点：转为人工来源并标记已确认，同时检查同名重复。"""
    existing = get_knowledge_point(kp_id)
    if existing is None:
        raise ValueError("知识点不存在。")
    clean, key = _validate_kp_name(knowledge_point)
    imp = (
        _normalize_importance(importance)
        if importance is not None
        else existing["importance"]
    )
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        duplicate = conn.execute(
            "SELECT id FROM question_knowledge_points "
            "WHERE question_id = ? AND id != ?",
            (existing["question_id"], kp_id),
        ).fetchall()
        for row in duplicate:
            other = conn.execute(
                "SELECT knowledge_point FROM question_knowledge_points WHERE id = ?",
                (row["id"],),
            ).fetchone()
            if other and normalize_knowledge_point_name(other["knowledge_point"]) == key:
                raise ValueError("该题已存在同名知识点，请直接确认或修改已有条目。")
        conn.execute(
            "UPDATE question_knowledge_points SET knowledge_point = ?, source = 'manual', "
            "confidence = NULL, importance = ?, verified = 1 WHERE id = ?",
            (clean, imp, kp_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_knowledge_point(kp_id)


def confirm_knowledge_point(kp_id) -> dict:
    """人工确认 AI 识别结果：保留来源，仅标记已人工确认。"""
    existing = get_knowledge_point(kp_id)
    if existing is None:
        raise ValueError("知识点不存在。")
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE question_knowledge_points SET verified = 1 WHERE id = ?", (kp_id,)
        )
        conn.commit()
    finally:
        conn.close()
    return get_knowledge_point(kp_id)


def delete_knowledge_point(kp_id) -> bool:
    """人工删除单条知识点。"""
    conn = get_connection()
    try:
        cur = conn.execute(
            "DELETE FROM question_knowledge_points WHERE id = ?", (kp_id,)
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def get_knowledge_point_stats(pdf_id, low_confidence_threshold=0.6) -> dict:
    """统计某 PDF 的知识点总数、待人工确认数与低置信度待确认数。"""
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN k.verified = 0 THEN 1 ELSE 0 END), 0) AS pending,
                   COALESCE(SUM(CASE WHEN k.verified = 0
                                      AND k.confidence IS NOT NULL
                                      AND k.confidence < ? THEN 1 ELSE 0 END), 0)
                       AS low_confidence
            FROM question_knowledge_points k
            JOIN questions q ON q.id = k.question_id
            WHERE q.pdf_id = ?
            """,
            (float(low_confidence_threshold), pdf_id),
        ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "pending": int(row["pending"] or 0),
            "low_confidence": int(row["low_confidence"] or 0),
        }
    finally:
        conn.close()


def replace_ai_knowledge_points(qid, points, content_hash) -> dict:
    """用 AI 结果安全对账某题知识点。

    - 人工来源或已人工确认的知识点完全保留，不修改、不删除；
    - 仅对未确认的 AI 知识点做原地更新/新增/删除过期项；
    - 同一题内同名知识点去重，并过滤与当前题型同名的条目；
    - 与 kp_ai_hash 更新处于同一事务，失败整体回滚。
    """
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        qrow = conn.execute(
            "SELECT * FROM questions WHERE id = ?", (qid,)
        ).fetchone()
        if qrow is None:
            raise ValueError("题目不存在。")
        q = dict(qrow)
        if not is_question_analyzable(q):
            raise ValueError("题目未确认或内容无效，拒绝保存 AI 知识点。")

        qtype_key = normalize_knowledge_point_name(q.get("question_type"))
        candidates = {}
        for p in points or []:
            if isinstance(p, str):
                name = p
                imp = KP_IMPORTANCE_SECONDARY
                conf = 0.5
            elif isinstance(p, dict):
                name = p.get("knowledge_point") or p.get("name")
                imp = _normalize_importance(p.get("importance"))
                try:
                    raw_conf = p.get("confidence")
                    conf = float(raw_conf) if raw_conf is not None else 0.5
                except (TypeError, ValueError):
                    conf = 0.5
                conf = max(0.0, min(1.0, conf))
            else:
                continue
            try:
                clean, key = _validate_kp_name(name)
            except ValueError:
                continue
            if key == qtype_key:
                continue
            if key in candidates:
                prev = candidates[key]
                if imp == KP_IMPORTANCE_PRIMARY:
                    prev["importance"] = KP_IMPORTANCE_PRIMARY
                prev["confidence"] = max(prev["confidence"], conf)
                continue
            candidates[key] = {
                "knowledge_point": clean,
                "importance": imp,
                "confidence": conf,
            }

        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM question_knowledge_points WHERE question_id = ? ORDER BY id ASC",
                (qid,),
            ).fetchall()
        ]
        protected_keys = {
            normalize_knowledge_point_name(r["knowledge_point"])
            for r in rows
            if r.get("source") != KP_SOURCE_AI or r.get("verified")
        }
        existing_unverified = {}
        removed = 0
        for r in rows:
            if r.get("source") != KP_SOURCE_AI or r.get("verified"):
                continue
            key = normalize_knowledge_point_name(r["knowledge_point"])
            if (
                key in protected_keys
                or key not in candidates
                or key in existing_unverified
            ):
                conn.execute(
                    "DELETE FROM question_knowledge_points WHERE id = ?", (r["id"],)
                )
                removed += 1
            else:
                existing_unverified[key] = r

        inserted = 0
        updated = 0
        for key, cand in candidates.items():
            if key in protected_keys:
                continue
            old = existing_unverified.get(key)
            if old is not None:
                conn.execute(
                    "UPDATE question_knowledge_points SET knowledge_point = ?, "
                    "source = 'ai', confidence = ?, importance = ?, verified = 0 "
                    "WHERE id = ?",
                    (
                        cand["knowledge_point"],
                        cand["confidence"],
                        cand["importance"],
                        old["id"],
                    ),
                )
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO question_knowledge_points "
                    "(question_id, knowledge_point, source, confidence, importance, verified) "
                    "VALUES (?, ?, 'ai', ?, ?, 0)",
                    (
                        qid,
                        cand["knowledge_point"],
                        cand["confidence"],
                        cand["importance"],
                    ),
                )
                inserted += 1

        conn.execute(
            "UPDATE questions SET kp_ai_hash = ? WHERE id = ?", (content_hash, qid)
        )
        conn.commit()
        return {
            "inserted": inserted,
            "updated": updated,
            "removed": removed,
            "preserved": len(protected_keys),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_knowledge_points(qid, points, source="manual") -> None:
    """兼容旧接口：按来源同步知识点，不再整题删除所有来源。

    - manual：只同步人工行，保留 AI 行；同题已有同名条目时原地转为人工；
    - ai：只同步未确认的 AI 行，保留人工行和已确认的 AI 行；
    - 新 AI 识别写入请使用 replace_ai_knowledge_points（含内容哈希事务）。
    """
    if get_question(qid) is None:
        raise ValueError("题目不存在。")
    src = KP_SOURCE_AI if str(source or "").strip().lower() == "ai" else KP_SOURCE_MANUAL
    cleaned = {}
    for p in points or []:
        if isinstance(p, dict):
            name = p.get("knowledge_point") or p.get("name")
            imp = _normalize_importance(p.get("importance"))
            raw_conf = p.get("confidence")
            if src == KP_SOURCE_AI:
                try:
                    conf = (
                        max(0.0, min(1.0, float(raw_conf)))
                        if raw_conf is not None
                        else 0.5
                    )
                except (TypeError, ValueError):
                    conf = 0.5
            else:
                conf = None
        else:
            name = p
            imp = KP_IMPORTANCE_SECONDARY
            conf = 0.5 if src == KP_SOURCE_AI else None
        try:
            clean, key = _validate_kp_name(name)
        except ValueError:
            continue
        if key not in cleaned:
            cleaned[key] = {
                "knowledge_point": clean,
                "importance": imp,
                "confidence": conf,
            }

    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM question_knowledge_points WHERE question_id = ? ORDER BY id ASC",
                (qid,),
            ).fetchall()
        ]
        if src == KP_SOURCE_AI:
            protected_keys = {
                normalize_knowledge_point_name(r["knowledge_point"])
                for r in rows
                if r.get("source") != KP_SOURCE_AI or r.get("verified")
            }
        else:
            protected_keys = {
                normalize_knowledge_point_name(r["knowledge_point"])
                for r in rows
                if r.get("source") != KP_SOURCE_MANUAL
            }

        existing_same = {}
        for r in rows:
            if r.get("source") != src:
                continue
            if src == KP_SOURCE_AI and r.get("verified"):
                continue
            key = normalize_knowledge_point_name(r["knowledge_point"])
            if (
                key in protected_keys
                or key not in cleaned
                or key in existing_same
            ):
                conn.execute(
                    "DELETE FROM question_knowledge_points WHERE id = ?", (r["id"],)
                )
            else:
                existing_same[key] = r

        verified_flag = 0 if src == KP_SOURCE_AI else 1
        for key, cand in cleaned.items():
            if key in protected_keys:
                continue
            old = existing_same.get(key)
            if old is not None:
                conn.execute(
                    "UPDATE question_knowledge_points SET knowledge_point = ?, "
                    "source = ?, confidence = ?, importance = ?, verified = ? "
                    "WHERE id = ?",
                    (
                        cand["knowledge_point"],
                        src,
                        cand["confidence"],
                        cand["importance"],
                        verified_flag,
                        old["id"],
                    ),
                )
            else:
                conn.execute(
                    "INSERT INTO question_knowledge_points "
                    "(question_id, knowledge_point, source, confidence, importance, verified) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        qid,
                        cand["knowledge_point"],
                        src,
                        cand["confidence"],
                        cand["importance"],
                        verified_flag,
                    ),
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def clear_review_questions(pdf_id, course_id=None) -> dict:
    """一键清空当前试卷中待复核题目的正文与错误识别内容，并标记为已确认。

    - 只处理 needs_review=1 或 status='needs_review' 的题目；
    - 保留题号、题型、来源页码、原题图片区域与题目记录本身；
    - 清空题干、选项、分值，并清理该题已有关联知识点；
    - 已确认的题目不受影响；不删除任何题目记录。
    """
    conn = get_connection()
    try:
        sql = (
            "SELECT id FROM questions WHERE pdf_id = ? "
            "AND (needs_review = 1 OR status = 'needs_review')"
        )
        params = [pdf_id]
        if course_id is not None:
            sql += " AND course_id = ?"
            params.append(course_id)
        rows = conn.execute(sql, params).fetchall()
        ids = [r["id"] for r in rows]
        for qid in ids:
            conn.execute(
                """
                UPDATE questions
                SET stem = '', options_json = '[]', score = NULL,
                    status = 'confirmed', content_status = 'cleared', needs_review = 0,
                    updated_at = datetime('now', 'localtime')
                WHERE id = ?
                """,
                (qid,),
            )
            conn.execute(
                "DELETE FROM question_knowledge_points WHERE question_id = ?", (qid,)
            )
        conn.commit()
        return {"cleared": len(ids)}
    finally:
        conn.close()


def is_question_analyzable(q) -> bool:
    """AI 分析准入判断：复核状态、内容状态与题干有效性三者同时满足。"""
    return bool(
        q.get("status") == STATUS_CONFIRMED
        and not q.get("needs_review")
        and (q.get("content_status") or CONTENT_STATUS_VALID) == CONTENT_STATUS_VALID
        and (q.get("stem") or "").strip()
    )


def list_questions_for_analysis(pdf_id) -> list:
    """返回可供后续 AI 分析的题目：仅限已确认、内容有效且题干非空的题目。"""
    return [q for q in list_questions(pdf_id) if is_question_analyzable(q)]
