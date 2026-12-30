# -*- coding: utf-8 -*-
"""
数据库模块
负责 SQLite 连接、建表。上层业务逻辑请使用 services 包。
"""
import sqlite3

import config


def get_connection() -> sqlite3.Connection:
    """获取一个数据库连接，返回的行可以按列名访问（字典风格）。"""
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    # 开启外键约束（删除课程时级联删除对应的真题记录）
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """初始化数据库：创建所需的数据表（如果不存在）。"""
    conn = get_connection()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS courses (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                name              TEXT    NOT NULL,
                base_level        TEXT    NOT NULL,
                days_until_exam   INTEGER NOT NULL,
                exam_date         TEXT,
                daily_study_hours REAL    NOT NULL,
                total_score       REAL    NOT NULL,
                target_score      REAL    NOT NULL,
                created_at        TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
            );

            CREATE TABLE IF NOT EXISTS course_pdfs (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id     INTEGER NOT NULL,
                original_name TEXT    NOT NULL,
                stored_name   TEXT    NOT NULL,
                uploaded_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
            );

            -- 试卷实体：一个 PDF 可包含多套试卷；旧题在未确认归属前 paper_id 保持 NULL
            CREATE TABLE IF NOT EXISTS exam_papers (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id   INTEGER NOT NULL,
                pdf_id      INTEGER NOT NULL,
                name        TEXT    NOT NULL,
                year        TEXT,
                page_start  INTEGER NOT NULL,
                page_end    INTEGER NOT NULL,
                notes       TEXT,
                created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
                FOREIGN KEY (pdf_id) REFERENCES course_pdfs (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_exam_papers_pdf_id ON exam_papers (pdf_id);
            CREATE INDEX IF NOT EXISTS idx_exam_papers_pdf_pages
                ON exam_papers (pdf_id, page_start, page_end);

            -- API 设置表：只保存一行（id = 1），用于持久化 API 配置
            CREATE TABLE IF NOT EXISTS api_settings (
                id               INTEGER PRIMARY KEY CHECK (id = 1),
                base_url         TEXT    NOT NULL,
                api_key          TEXT    NOT NULL,
                model            TEXT    NOT NULL,
                max_input_tokens INTEGER NOT NULL,
                updated_at       TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
            );

            -- PDF 解析页面表：记录每页图片、识别状态与整页 OCR 结果
            CREATE TABLE IF NOT EXISTS pdf_pages (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                pdf_id         INTEGER NOT NULL,
                course_id      INTEGER NOT NULL,
                page_no        INTEGER NOT NULL,
                image_path     TEXT    NOT NULL,
                image_width    INTEGER,
                image_height   INTEGER,
                ocr_status     TEXT    NOT NULL DEFAULT 'pending',
                ocr_text       TEXT,
                ocr_confidence REAL,
                ocr_engine     TEXT,
                error_message  TEXT,
                updated_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                UNIQUE (pdf_id, page_no),
                FOREIGN KEY (pdf_id) REFERENCES course_pdfs (id) ON DELETE CASCADE
            );

            -- OCR 逐行结果表：保存文字、置信度和文字框坐标
            CREATE TABLE IF NOT EXISTS pdf_page_lines (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                page_id    INTEGER NOT NULL,
                line_index INTEGER NOT NULL,
                text       TEXT    NOT NULL,
                confidence REAL,
                box_json   TEXT,
                FOREIGN KEY (page_id) REFERENCES pdf_pages (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_pdf_pages_pdf_id ON pdf_pages (pdf_id);
            CREATE INDEX IF NOT EXISTS idx_pdf_page_lines_page_id ON pdf_page_lines (page_id);

            -- 题目表：保存拆分后的每道题
            CREATE TABLE IF NOT EXISTS questions (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id         INTEGER NOT NULL,
                pdf_id            INTEGER NOT NULL,
                paper_name        TEXT,
                year              TEXT,
                question_no       TEXT,
                question_type     TEXT,
                stem              TEXT,
                options_json      TEXT,
                score             TEXT,
                page_start        INTEGER,
                page_end          INTEGER,
                image_region_json TEXT,
                status            TEXT    NOT NULL DEFAULT 'draft',
                content_status    TEXT    NOT NULL DEFAULT 'valid',
                kp_ai_hash        TEXT,
                paper_id          INTEGER,
                needs_review      INTEGER NOT NULL DEFAULT 0,
                parent_id         INTEGER,
                confidence        REAL,
                order_index       INTEGER NOT NULL DEFAULT 0,
                created_at        TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at        TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (pdf_id) REFERENCES course_pdfs (id) ON DELETE CASCADE,
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
                FOREIGN KEY (paper_id) REFERENCES exam_papers (id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_questions_pdf_id ON questions (pdf_id);

            -- 题目知识点表：一个题目可对应多个知识点（后续 AI 识别写入）
            CREATE TABLE IF NOT EXISTS question_knowledge_points (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                question_id     INTEGER NOT NULL,
                knowledge_point TEXT    NOT NULL,
                source          TEXT    NOT NULL DEFAULT 'manual',
                confidence      REAL,
                importance      TEXT    NOT NULL DEFAULT 'secondary',
                verified        INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (question_id) REFERENCES questions (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_qkp_question_id ON question_knowledge_points (question_id);

            -- 重新拆题历史：记录替换批次、新旧题目 ID 集合及旧题快照，
            -- 保证旧题目与新题目的替换关系可追溯；原始 PDF/页面图/OCR 数据不在此表范围。
            CREATE TABLE IF NOT EXISTS question_resplit_runs (
                id                          INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id                   INTEGER NOT NULL,
                pdf_id                      INTEGER NOT NULL,
                replaced_count              INTEGER NOT NULL DEFAULT 0,
                replaced_confirmed_count    INTEGER NOT NULL DEFAULT 0,
                new_count                   INTEGER NOT NULL DEFAULT 0,
                replaced_question_ids_json  TEXT    NOT NULL DEFAULT '[]',
                new_question_ids_json       TEXT    NOT NULL DEFAULT '[]',
                old_snapshot_json           TEXT    NOT NULL DEFAULT '[]',
                confirmed_replacement       INTEGER NOT NULL DEFAULT 0,
                created_at                  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
                FOREIGN KEY (pdf_id) REFERENCES course_pdfs (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_question_resplit_runs_pdf_id
                ON question_resplit_runs (pdf_id);

            -- 考情分析缓存：确定性统计 + AI 解读；失败记录不覆盖历史成功记录
            CREATE TABLE IF NOT EXISTS analysis_runs (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id       INTEGER NOT NULL,
                data_hash       TEXT    NOT NULL,
                stats_json      TEXT    NOT NULL,
                ai_interpretation TEXT,
                model           TEXT,
                status          TEXT    NOT NULL DEFAULT 'success',
                created_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_analysis_runs_course_created
                ON analysis_runs (course_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_analysis_runs_lookup
                ON analysis_runs (course_id, data_hash, status);

            -- 复习计划主表：一个课程可有多个计划，严格绑定 course_id。
            CREATE TABLE IF NOT EXISTS review_plans (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id           INTEGER NOT NULL,
                name                TEXT    NOT NULL,
                start_date          TEXT    NOT NULL,
                exam_date           TEXT    NOT NULL,
                daily_minutes       INTEGER NOT NULL,
                daily_task_limit    INTEGER NOT NULL DEFAULT 0,
                weekly_study_days   INTEGER NOT NULL DEFAULT 7,
                study_on_exam_day   INTEGER NOT NULL DEFAULT 0,
                preferences_json    TEXT    NOT NULL DEFAULT '[]',
                current_version_id  INTEGER,
                created_at          TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at          TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_review_plans_course_id ON review_plans (course_id);

            -- 计划版本表：每次 AI 生成/重新生成/手动建档记录一个版本，保留历史；
            -- 当前版本指向通过 review_plans.current_version_id 维护（服务层校验归属）。
            CREATE TABLE IF NOT EXISTS review_plan_versions (
                id                      INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id                 INTEGER NOT NULL,
                version_no              INTEGER NOT NULL,
                source                  TEXT    NOT NULL,
                status                  TEXT    NOT NULL DEFAULT 'draft',
                params_snapshot_json    TEXT    NOT NULL DEFAULT '{}',
                data_signature          TEXT,
                ai_payload_json         TEXT,
                ai_raw_json             TEXT,
                progress_snapshot_json  TEXT,
                task_count              INTEGER NOT NULL DEFAULT 0,
                note                    TEXT,
                model                   TEXT,
                created_at              TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (plan_id) REFERENCES review_plans (id) ON DELETE CASCADE,
                UNIQUE (plan_id, version_no)
            );

            CREATE INDEX IF NOT EXISTS idx_review_plan_versions_plan_id
                ON review_plan_versions (plan_id);

            -- 复习任务表：绑定计划与版本；完成状态独立持久化；
            -- ai_snapshot_json 保存 AI 原始建议（可空，手动任务无原始快照）。
            CREATE TABLE IF NOT EXISTS review_tasks (
                id                    INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id               INTEGER NOT NULL,
                version_id            INTEGER NOT NULL,
                day_index             INTEGER NOT NULL,
                planned_date          TEXT    NOT NULL,
                title                 TEXT    NOT NULL,
                goal                  TEXT,
                duration_minutes      INTEGER NOT NULL,
                content               TEXT,
                method                TEXT,
                knowledge_points_json TEXT    NOT NULL DEFAULT '[]',
                question_ids_json     TEXT    NOT NULL DEFAULT '[]',
                is_completed          INTEGER NOT NULL DEFAULT 0,
                completed_at          TEXT,
                ai_snapshot_json      TEXT,
                user_modified         INTEGER NOT NULL DEFAULT 0,
                order_index           INTEGER NOT NULL DEFAULT 0,
                created_at            TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at            TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (plan_id) REFERENCES review_plans (id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES review_plan_versions (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_review_tasks_plan_date ON review_tasks (plan_id, planned_date);
            CREATE INDEX IF NOT EXISTS idx_review_tasks_version_id ON review_tasks (version_id);

            -- AI 教学会话：一个课程可有多个会话，严格绑定 course_id（删除课程级联删除）。
            CREATE TABLE IF NOT EXISTS ai_teaching_sessions (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id   INTEGER NOT NULL,
                title       TEXT    NOT NULL,
                mode        TEXT    NOT NULL DEFAULT 'mock',
                created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_ai_teaching_sessions_course
                ON ai_teaching_sessions (course_id);

            -- AI 教学消息：保存提问、结构化内容、原始文本、状态与错误信息。
            CREATE TABLE IF NOT EXISTS ai_teaching_messages (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id       INTEGER NOT NULL,
                role             TEXT    NOT NULL,
                task_type        TEXT,
                user_input_json  TEXT,
                content_json     TEXT,
                raw_text         TEXT,
                status           TEXT    NOT NULL DEFAULT 'success',
                error_message    TEXT,
                mode             TEXT    NOT NULL DEFAULT 'mock',
                created_at       TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (session_id) REFERENCES ai_teaching_sessions (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_ai_teaching_messages_session
                ON ai_teaching_messages (session_id);

            -- 考前速记主表：一门课程一份当前速记包（生成→校验→保存→后续直接读取，
            -- 不重复生成；删除课程级联删除）。
            CREATE TABLE IF NOT EXISTS quick_memory_packs (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id      INTEGER NOT NULL,
                source         TEXT    NOT NULL DEFAULT 'system',
                title          TEXT,
                status         TEXT    NOT NULL DEFAULT 'active',
                data_signature TEXT,
                content_note   TEXT,
                item_count     INTEGER NOT NULL DEFAULT 0,
                card_count     INTEGER NOT NULL DEFAULT 0,
                quiz_count     INTEGER NOT NULL DEFAULT 0,
                model          TEXT,
                created_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
                UNIQUE (course_id)
            );

            CREATE INDEX IF NOT EXISTS idx_quick_memory_packs_course
                ON quick_memory_packs (course_id);

            -- 速记条目：概念 / 公式 / 易错点（kind 区分，content_json 存按类型结构化的字段）。
            CREATE TABLE IF NOT EXISTS quick_memory_items (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                pack_id          INTEGER NOT NULL,
                course_id        INTEGER NOT NULL,
                kind             TEXT    NOT NULL,
                phase            TEXT    NOT NULL,
                chapter          TEXT,
                name             TEXT    NOT NULL,
                summary          TEXT,
                content_json     TEXT    NOT NULL DEFAULT '{}',
                importance       TEXT    NOT NULL DEFAULT 'understand',
                importance_basis TEXT,
                source           TEXT    NOT NULL DEFAULT 'system',
                search_text      TEXT,
                order_index      INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (pack_id) REFERENCES quick_memory_packs (id) ON DELETE CASCADE,
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_qm_items_pack ON quick_memory_items (pack_id);
            CREATE INDEX IF NOT EXISTS idx_qm_items_course_kind ON quick_memory_items (course_id, kind);

            -- 快速记忆卡片：正面/背面，可翻面、按章节查看、标记掌握/需复习。
            CREATE TABLE IF NOT EXISTS quick_memory_cards (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                pack_id     INTEGER NOT NULL,
                course_id   INTEGER NOT NULL,
                chapter     TEXT,
                front       TEXT    NOT NULL,
                back        TEXT    NOT NULL,
                source      TEXT    NOT NULL DEFAULT 'system',
                order_index INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (pack_id) REFERENCES quick_memory_packs (id) ON DELETE CASCADE,
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_qm_cards_pack ON quick_memory_cards (pack_id);

            -- 快速自测题：来自本次速记内容，填空/判断/简答为主（不做复杂计算题）。
            CREATE TABLE IF NOT EXISTS quick_memory_quiz (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                pack_id     INTEGER NOT NULL,
                course_id   INTEGER NOT NULL,
                qtype       TEXT    NOT NULL DEFAULT '简答',
                question    TEXT    NOT NULL,
                answer      TEXT,
                explanation TEXT,
                order_index INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (pack_id) REFERENCES quick_memory_packs (id) ON DELETE CASCADE,
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_qm_quiz_pack ON quick_memory_quiz (pack_id);

            -- 速记学习状态：掌握 / 需要复习（按课程 + 条目类型 + 条目 id 唯一，刷新/重进后保留）。
            CREATE TABLE IF NOT EXISTS quick_memory_progress (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id  INTEGER NOT NULL,
                item_type  TEXT    NOT NULL,
                item_id    INTEGER NOT NULL,
                status     TEXT    NOT NULL,
                updated_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
                UNIQUE (course_id, item_type, item_id)
            );

            CREATE INDEX IF NOT EXISTS idx_qm_progress_course ON quick_memory_progress (course_id);
            """
        )
        # 兼容旧库：为已存在的 questions 表补充新增列
        existing_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(questions)").fetchall()
        }
        if "parent_id" not in existing_cols:
            conn.execute("ALTER TABLE questions ADD COLUMN parent_id INTEGER")
        if "confidence" not in existing_cols:
            conn.execute("ALTER TABLE questions ADD COLUMN confidence REAL")
        if "content_status" not in existing_cols:
            # 内容有效性状态：valid（内容有效，仍需复核状态为 confirmed 才能分析）
            # / cleared（已清空或人工清空，不参与 AI 分析）。
            conn.execute(
                "ALTER TABLE questions ADD COLUMN content_status TEXT NOT NULL DEFAULT 'valid'"
            )
            # 旧库中已确认但题干为空的题明确标记为已清空；只更新新增标记字段，
            # 不改动正文、状态、题号、题型或其他既有数据。
            conn.execute(
                "UPDATE questions SET content_status = 'cleared' "
                "WHERE status = 'confirmed' AND TRIM(COALESCE(stem, '')) = ''"
            )
        if "kp_ai_hash" not in existing_cols:
            # 记录最近一次成功的 AI 知识点识别所对应的题目内容哈希；
            # 仅用于跳过内容未变化的重复识别，不参与题目有效性判断。
            conn.execute("ALTER TABLE questions ADD COLUMN kp_ai_hash TEXT")
        if "paper_id" not in existing_cols:
            # 添加可空外键列：已有题目的 paper_id 保持 NULL，不自动猜测归属；
            # 删除试卷时数据库层面解除题目关联，绝不删除题目。
            conn.execute(
                "ALTER TABLE questions ADD COLUMN paper_id INTEGER "
                "REFERENCES exam_papers (id) ON DELETE SET NULL"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_questions_paper_id ON questions (paper_id)"
        )

        # 知识点表增量迁移：保留旧数据，仅为旧表补充新字段。
        qkp_cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(question_knowledge_points)").fetchall()
        }
        if "confidence" not in qkp_cols:
            conn.execute(
                "ALTER TABLE question_knowledge_points ADD COLUMN confidence REAL"
            )
        if "importance" not in qkp_cols:
            conn.execute(
                "ALTER TABLE question_knowledge_points ADD COLUMN importance "
                "TEXT NOT NULL DEFAULT 'secondary'"
            )
        if "verified" not in qkp_cols:
            conn.execute(
                "ALTER TABLE question_knowledge_points ADD COLUMN verified "
                "INTEGER NOT NULL DEFAULT 0"
            )
            # 旧数据里非 AI 来源的知识点视为人工知识点，标记为已人工确认。
            conn.execute(
                "UPDATE question_knowledge_points SET verified = 1 WHERE source != 'ai'"
            )

        # 课程表增量迁移：新增考试日期实际日期列（旧数据为 NULL，表示待用户确认，
        # 绝不根据 days_until_exam 反向推算日期冒充已确认日期）。
        course_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(courses)").fetchall()
        }
        if "exam_date" not in course_cols:
            conn.execute("ALTER TABLE courses ADD COLUMN exam_date TEXT")

        conn.commit()
    finally:
        conn.close()
