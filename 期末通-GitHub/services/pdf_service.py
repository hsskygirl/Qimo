# -*- coding: utf-8 -*-
"""
PDF 提取与解析服务
- 使用 PyMuPDF 读取 PDF、获取总页数、把每页渲染成图片并保存；
- 使用本地 OCR 服务识别每页文字，并把文字、页码、置信度、坐标保存到 SQLite；
- 已生成的页面图片会被复用，不重复生成。
"""
import json
import os

import pymupdf

import config
from database import get_connection
from services import ocr_service

# 页面渲染参数（200 DPI，清晰度足够 OCR，文件也不会过大）
RENDER_DPI = 200
JPEG_QUALITY = 90

# OCR 平均置信度低于此值时标记为待复核
LOW_CONFIDENCE_THRESHOLD = 0.5

STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_REVIEW = "review"
STATUS_FAILED = "failed"


def validate_pdf_bytes(original_name: str, data: bytes) -> dict:
    """校验上传的 PDF 字节流（创建课程前调用，任何失败都不落库）。

    校验项：非空、大小上限、可被 PyMuPDF 打开、无需密码、至少 1 页。
    返回：
        {"ok": True,  "page_count": int, "error": None}
        {"ok": False, "page_count": None, "error": str}
    """
    display = original_name or "未命名文件"
    if not data:
        return {
            "ok": False,
            "page_count": None,
            "error": f"「{display}」内容为空，不是有效的 PDF 文件。",
        }

    max_bytes = config.MAX_PDF_SIZE_MB * 1024 * 1024
    if len(data) > max_bytes:
        return {
            "ok": False,
            "page_count": None,
            "error": (
                f"「{display}」大小约 {len(data) / (1024 * 1024):.1f} MB，"
                f"超过 {config.MAX_PDF_SIZE_MB} MB 上限，请压缩或拆分后再上传。"
            ),
        }

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        return {
            "ok": False,
            "page_count": None,
            "error": f"「{display}」不是有效的 PDF 文件（已损坏或格式不正确）。",
        }
    try:
        if doc.needs_pass:
            return {
                "ok": False,
                "page_count": None,
                "error": f"「{display}」是加密 PDF，请先解除密码保护后再上传。",
            }
        page_count = doc.page_count
        if page_count < 1:
            return {
                "ok": False,
                "page_count": None,
                "error": f"「{display}」页数为 0，请上传至少 1 页的 PDF。",
            }
        return {"ok": True, "page_count": page_count, "error": None}
    finally:
        doc.close()


def get_pdf_record(pdf_id: int) -> dict:
    """查询某条真题 PDF 记录。"""
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM course_pdfs WHERE id = ?", (pdf_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ValueError("未找到该 PDF 记录。")
    return dict(row)


def _pdf_abs_path(record: dict) -> str:
    return os.path.join(config.UPLOAD_DIR, str(record["course_id"]), record["stored_name"])


def _open_pdf_doc(pdf_path: str):
    """以只读方式打开 PDF，失败时抛出带清晰中文原因的异常。"""
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError("找不到上传的 PDF 文件，可能已被移动或删除。")
    try:
        return pymupdf.open(pdf_path)
    except Exception as exc:
        raise ValueError(f"PDF 文件无法打开（可能已损坏或加密）：{exc}") from exc


def get_pdf_page_count(pdf_id: int) -> int:
    """读取 PDF 总页数（只读打开，不修改原 PDF）。"""
    record = get_pdf_record(pdf_id)
    pdf_path = _pdf_abs_path(record)
    doc = _open_pdf_doc(pdf_path)
    try:
        return doc.page_count
    finally:
        doc.close()


def _image_rel_path(pdf_id: int, page_no: int) -> str:
    """页面图片相对 data 目录的路径。"""
    return f"exam_pages/{pdf_id}/page_{page_no:04d}.jpg"


def get_page_image_path(page: dict) -> str:
    """根据 pdf_pages 记录返回页面图片的绝对路径。"""
    return os.path.join(config.DATA_DIR, page["image_path"])


def list_pages(pdf_id: int) -> list:
    """返回某 PDF 的所有页面记录（按页码升序）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM pdf_pages WHERE pdf_id = ? ORDER BY page_no ASC", (pdf_id,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def list_page_lines(page_id: int) -> list:
    """返回某页的逐行识别结果（含文字、置信度、坐标 JSON）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM pdf_page_lines WHERE page_id = ? ORDER BY line_index ASC",
            (page_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _upsert_page(
    pdf_id: int,
    course_id: int,
    page_no: int,
    image_path: str,
    width=None,
    height=None,
) -> None:
    """登记页面记录；已存在时只更新图片信息，保留已有 OCR 结果。"""
    conn = get_connection()
    try:
        existing = conn.execute(
            "SELECT id FROM pdf_pages WHERE pdf_id = ? AND page_no = ?", (pdf_id, page_no)
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO pdf_pages
                    (pdf_id, course_id, page_no, image_path, image_width, image_height)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (pdf_id, course_id, page_no, image_path, width, height),
            )
        else:
            conn.execute(
                """
                UPDATE pdf_pages
                SET course_id = ?, image_path = ?,
                    image_width = COALESCE(?, image_width),
                    image_height = COALESCE(?, image_height)
                WHERE id = ?
                """,
                (course_id, image_path, width, height, existing["id"]),
            )
        conn.commit()
    finally:
        conn.close()


def _read_image_size(path: str):
    """读取已存在图片的像素尺寸。"""
    try:
        from PIL import Image

        with Image.open(path) as img:
            return img.size
    except Exception:
        return None, None


def ensure_page_images(pdf_id: int, progress_callback=None) -> dict:
    """把 PDF 每页渲染成图片并登记到数据库。

    已存在的页面图片不会重复生成。
    返回：{"page_count": int, "rendered": int, "skipped": int}
    """
    record = get_pdf_record(pdf_id)
    pdf_path = _pdf_abs_path(record)
    doc = _open_pdf_doc(pdf_path)
    try:
        total = doc.page_count
        rendered = 0
        skipped = 0
        zoom = RENDER_DPI / 72.0
        for page_no in range(1, total + 1):
            image_rel = _image_rel_path(pdf_id, page_no)
            image_abs = os.path.join(config.DATA_DIR, image_rel)
            os.makedirs(os.path.dirname(image_abs), exist_ok=True)

            if os.path.isfile(image_abs) and os.path.getsize(image_abs) > 0:
                # 图片已存在，直接复用，避免重复生成
                width, height = _read_image_size(image_abs)
                skipped += 1
            else:
                page = doc.load_page(page_no - 1)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                tmp_path = image_abs + ".part.jpg"
                pix.save(tmp_path, jpg_quality=JPEG_QUALITY)
                os.replace(tmp_path, image_abs)
                width, height = pix.width, pix.height
                rendered += 1

            _upsert_page(pdf_id, record["course_id"], page_no, image_rel, width, height)

            if progress_callback is not None:
                progress_callback(
                    {
                        "stage": "render",
                        "current": page_no,
                        "total": total,
                        "rendered": rendered,
                        "skipped": skipped,
                    }
                )
        return {"page_count": total, "rendered": rendered, "skipped": skipped}
    finally:
        doc.close()


def _update_page_ocr(
    page_id: int,
    status: str,
    text: str,
    confidence,
    engine: str,
    error_message,
    lines,
) -> None:
    """保存一页的 OCR 结果（先删除旧行，再写入新行）。"""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM pdf_page_lines WHERE page_id = ?", (page_id,))
        if lines:
            conn.executemany(
                """
                INSERT INTO pdf_page_lines (page_id, line_index, text, confidence, box_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        page_id,
                        i,
                        line["text"],
                        line["confidence"],
                        json.dumps(line["box"], ensure_ascii=False),
                    )
                    for i, line in enumerate(lines)
                ],
            )
        conn.execute(
            """
            UPDATE pdf_pages
            SET ocr_status = ?, ocr_text = ?, ocr_confidence = ?, ocr_engine = ?,
                error_message = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (status, text, confidence, engine, error_message, page_id),
        )
        conn.commit()
    finally:
        conn.close()


def parse_pdf(pdf_id: int, force: bool = False, progress_callback=None, page_numbers=None) -> dict:
    """解析一个 PDF：生成页面图片，并对每页做本地 OCR 识别。

    参数：
        force: 为 True 时，已识别成功的页面也会重新识别；
        progress_callback: 进度回调，接收 {"stage": "render"/"ocr", ...} 字典；
        page_numbers: 可选，只识别指定页码（列表），用于单页测试。
    返回：
        {"total": 识别的总页数, "done": 成功页数, "review": 待复核页数,
         "failed": 失败页数, "skipped": 跳过页数}
    """
    ensure_page_images(pdf_id, progress_callback=progress_callback)
    pages = list_pages(pdf_id)

    if page_numbers is not None:
        wanted = set(int(n) for n in page_numbers)
        pages = [p for p in pages if int(p["page_no"]) in wanted]

    engine_name = ocr_service.engine_version()
    total = len(pages)
    counts = {"done": 0, "review": 0, "failed": 0, "skipped": 0}

    for index, page in enumerate(pages, start=1):
        # 已成功识别的页面默认跳过，避免重复识别
        if not force and page["ocr_status"] == STATUS_DONE:
            counts["skipped"] += 1
            if progress_callback is not None:
                progress_callback(
                    {
                        "stage": "ocr",
                        "current": index,
                        "total": total,
                        "page_no": page["page_no"],
                        "status": "skipped",
                    }
                )
            continue

        image_path = get_page_image_path(page)
        status = STATUS_FAILED
        try:
            if not os.path.isfile(image_path):
                raise FileNotFoundError("页面图片不存在")
            result = ocr_service.ocr_image(image_path)
            lines = result["lines"]
            if not lines:
                status = STATUS_FAILED
                text = ""
                confidence = 0.0
                error_message = "未识别到文字（可能为空白页或识别失败），已保留原图，待人工复核。"
            else:
                text = "\n".join(line["text"] for line in lines)
                confidence = result["average_confidence"]
                if confidence < LOW_CONFIDENCE_THRESHOLD:
                    status = STATUS_REVIEW
                    error_message = "平均置信度较低，建议人工复核。"
                else:
                    status = STATUS_DONE
                    error_message = None
            _update_page_ocr(
                page["id"], status, text, confidence, engine_name, error_message, lines
            )
        except Exception:
            # 识别失败：保留原图，标记为待复核
            status = STATUS_FAILED
            _update_page_ocr(
                page["id"],
                status,
                "",
                None,
                engine_name,
                "OCR 识别失败，已保留原图，待人工复核。",
                [],
            )

        if status in counts:
            counts[status] += 1

        if progress_callback is not None:
            progress_callback(
                {
                    "stage": "ocr",
                    "current": index,
                    "total": total,
                    "page_no": page["page_no"],
                    "status": status,
                }
            )

    return {
        "total": total,
        "done": counts["done"],
        "review": counts["review"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
    }
