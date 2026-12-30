# 📚 期末通 · AI 期末复习助手

一个面向所有大学课程的通用本地复习助手，帮助你管理课程、保存历年真题 PDF、配置要使用的 AI 接口。当前已实现**课程管理**、**API 设置**、**PDF 本地 OCR 解析（测试版）**、**多学科题目拆分**、**考情分析**、**复习计划**、**AI 教学**与**考前速记**。

> 当前版本：课程管理 + API 设置 + PDF 本地 OCR + 多学科题目拆分 + 考情分析 + 复习计划 + AI 教学 + **考前速记**（模拟试卷模块已移除）
> 技术栈：Python + Streamlit + SQLite + PyMuPDF + RapidOCR（本地运行；PDF OCR 不调用任何付费 API，AI 功能需自行配置 API）

---

## 一、已实现功能

| 页面 / 模块 | 说明 |
| --- | --- |
| 顶部导航 | 固定六项：我的课程、PDF解析、考情分析、复习计划、AI教学、考前速记（顺序固定，当前项高亮，可直接切换，无需先进入课程详情；模拟试卷模块已移除） |
| 「我的课程」 | 展示课程卡片（名称、基础水平、距考试天数、目标分数、真题数量）；支持创建课程、编辑课程、删除课程（二次确认）、选择当前课程；无课程时显示空状态引导；工具栏含「⚙️ API 设置」入口 |
| 「创建课程」 | 填写课程名称、上传多个真题 PDF、基础水平、考试天数、每日学习时长、试卷总分、目标分数；全部必填校验；目标分 ≤ 总分；创建成功后自动设为当前课程 |
| 「API 设置」 | 配置 API Base URL（默认 `https://api.deepseek.com`）、API Key（密码框，不回显）、模型名称、最大输入 Token 数；支持测试连接与保存设置；设置保存在本地，重启后仍然有效 |
| 「PDF 解析」 | 读取当前课程的 PDF：选择已上传 PDF，手动开始识别；PyMuPDF 渲染为图片，RapidOCR 本地识别文字；逐页查看原图与 OCR 文字；单独查看识别失败 / 待复核页面 |
| 「题目拆分」（在 PDF 解析页内） | 学科无关：把已 OCR 的试卷按本地规则拆成独立题目；支持查看、编辑、标记待复核、重新拆分；试卷与年份管理 |
| 「考情分析」 | 读取当前课程：数据完整度、题型分布、高频知识点、跨试卷/跨年份、分值分析、AI 考情解读（可选）、原题溯源 |
| 「复习计划」 | 结合真实知识点/题目/试卷/考情，AI 生成结构化复习任务并严格校验；计划/版本/任务管理、版本预览后启用、任务完成与编辑持久化、多课程隔离、考试日期动态化 |
| 「AI 教学」 | 七种教学任务（知识点讲解 / 题目解析 / 公式讲解 / 错题辅导 / 举一反三 / 考前复习 / 连续追问）；支持 Markdown + LaTeX 数学公式渲染、多轮追问上下文、历史对话管理；内置完整提示词体系与统一 AI 适配架构；未配置 API 时以**演示模式（Mock）**运行，明确标注不冒充真实 AI |
| 考前速记 | 考前最后 30 分钟冲刺记忆：核心概念 / 必记公式 / 易错点与解题套路 / 快速自测四阶段；支持按章节 / 重要程度 / 关键词筛选、展开收起；快速记忆卡片可翻面、上一张/下一张、标记掌握/需复习、按章节查看；学习状态持久化。内容来源三选一（系统生成=本地免费 / 示例内容=演示 / AI 生成=显式触发），生成后保存、后续直接读取，绝不打开页面就调 AI |

数据持久化：课程信息、API 设置、OCR 结果、题目与知识点存入 `data/app.db`（SQLite）；真题 PDF 保存到 `data/uploads/<课程ID>/`；页面图片保存到 `data/exam_pages/<PDF记录ID>/`；每道题的原题裁剪图保存到 `data/question_images/<PDF记录ID>/`。题目支持大题小问父子关系（`parent_id`）、识别置信度（`confidence`）与多知识点（`question_knowledge_points`）。**关闭程序重新打开后数据仍在**，已生成的页面图片会复用、不重复生成。API Key 不会出现在页面明文、日志或报错信息中。

---

## 二、目录结构

```
期末通/
├── app.py                 # 程序入口（页面配置、初始化、顶部导航路由）
├── config.py              # 全局配置（路径；支持 QIMOTONG_DATA_DIR 环境变量覆盖）
├── database.py            # SQLite 连接与建表
├── requirements.txt       # 依赖清单
├── .streamlit/config.toml # 界面主题
├── services/
│   ├── course_service.py       # 课程业务逻辑（增删改查 + PDF 保存）
│   ├── api_settings_service.py # API 设置读写与校验
│   ├── ai_service.py           # 统一 AI 服务模块（兼容 OpenAI /chat/completions）
│   ├── pdf_service.py          # PDF 页面提取、OCR 结果保存与解析编排
│   ├── ocr_service.py          # RapidOCR 本地文字识别封装
│   ├── question_service.py     # 题目拆分、结构化与人工修改
│   ├── knowledge_service.py    # AI 知识点识别编排
│   ├── paper_service.py        # 试卷与年份管理
│   └── analysis_service.py     # 考情分析统计与缓存
│   ├── review_plan_service.py  # 复习计划数据层（计划/版本/任务）
│   ├── review_plan_ai.py       # 复习计划 AI 编排与校验
│   ├── ai_teaching_prompts.py  # AI 教学提示词体系（7 任务模板 + 动态变量注入 + 版本）
│   ├── ai_teaching_schemas.py  # AI 教学 JSON 响应结构与校验
│   ├── ai_teaching_mock.py     # AI 教学演示数据（Mock 模式，覆盖 7 任务）
│   ├── ai_teaching_context.py  # AI 教学会话/消息持久化与历史上下文管理
│   └── ai_teaching_service.py  # AI 教学编排层（Mock/真实 API、解析、回退、落库）
│   ├── quick_memory_service.py # 考前速记数据层 + 系统生成（基于真实知识点/考频）
│   └── quick_memory_ai.py      # 考前速记示例内容 + AI 生成编排（显式触发）
├── ui/
│   ├── navbar.py          # 顶部六项导航 + 全局 current_course_id 管理
│   ├── my_courses.py      # 我的课程模块（列表/创建/编辑/删除/选择 + API 设置入口）
│   ├── pdf_parse.py       # PDF 解析模块
│   ├── exam_analysis.py   # 考情分析模块
│   ├── review_plan.py     # 复习计划模块
│   ├── quick_memory.py    # 考前速记模块（30 分钟冲刺 + 四阶段 + 卡片 + 自测）
│   ├── placeholder.py     # 未选课程空状态
│   ├── api_settings.py    # API 设置表单
│   ├── question_panel.py  # 题目拆分面板
│   ├── paper_panel.py     # 试卷与年份管理面板
│   └── ai_teaching/       # AI 教学模块子包（页面/任务选择/输入/对话/内容渲染/历史）
├── utils/
│   ├── validators.py      # 表单校验
│   ├── formatting.py      # 数字格式化
│   └── markdown_latex.py  # Markdown + LaTeX 安全渲染（KaTeX + marked + DOMPurify）
├── tests/                 # 测试脚本（26 个，含导航/隔离/宿主/功能回归/复习计划/AI教学/考前速记）
└── data/                  # 运行时生成：app.db + uploads/ 原 PDF + exam_pages/ 页面图片 + question_images/ 题目裁剪图
```

---

## 三、环境要求

- Windows 系统
- Python 3.10 或更高版本（本项目使用 3.12 验证）

检查是否已安装 Python（在「命令提示符」或 PowerShell 里输入）：

```bat
python --version
```

---

## 四、启动项目（从 GitHub 下载后）

> 说明：本仓库**不包含**虚拟环境 `.venv` 与 `data` 数据目录（二者均为本地生成，已在 `.gitignore` 中排除）。首次运行前请先安装依赖，步骤见下。

### 第 1 步：进入项目目录

解压 / 克隆仓库后，在「命令提示符（cmd）」或 PowerShell 中 `cd` 到本 README 所在的项目目录（即包含 `app.py` 的文件夹）。

### 第 2 步：创建虚拟环境并安装依赖

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

> 如果下载慢（国内网络），把上面第 3 行换成清华镜像：
>
> ```bat
> pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
> ```

### 第 3 步：启动

```bat
streamlit run app.py
```

或者不激活环境，直接用一行命令：

```bat
.venv\Scripts\python.exe -m streamlit run app.py
```

运行后浏览器会自动打开（或手动访问）`http://localhost:8501`。按 `Ctrl + C` 可停止程序。

---

## 五、常见问题（新手向）

**1. 提示 `streamlit 不是内部或外部命令`**
说明没激活虚拟环境，或没安装依赖。请确认先执行了 `.venv\Scripts\activate`；若还没有 `.venv` 目录，先执行 `python -m venv .venv` 并 `pip install -r requirements.txt`。

**2. 提示 `No module named 'streamlit'`**
依赖没装好，执行：`.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple`

**3. 端口 8501 被占用**
换一个端口启动：
```bat
streamlit run app.py --server.port 8502
```

**4. 上传 PDF 后没保存？**
PDF 会保存到 `data/uploads/<课程ID>/` 目录；课程信息在 `data/app.db`。删除课程会一并删除对应 PDF。

**5. 想清空所有数据重新开始**
删除 `data` 目录即可（下次启动会自动重建）：
```bat
rmdir /s /q data
```

**6. API 设置保存在哪里？安全吗？**
API 设置（包括 API Key）保存在本机 `data/app.db` 中，重启后仍然有效；页面不会回显 API Key，日志与报错信息也不会输出 Key。请勿把 `data` 目录或数据库文件分享给他人。测试连接只发送极小请求（最多 1 个输出 Token），且不会自动保存尚未点击「保存设置」的内容。

**7. PDF 解析慢、公式识别不准？**
OCR 完全在本机用 CPU 运行，扫描页大约每页需要数秒到十几秒，16 页通常需要几分钟；处理过程中页面会显示进度。当前只做文字识别，**公式上下标、单位符号等识别不保证准确**（例如 `10⁻²³` 可能识别不完整），这是已知限制，后续会采用「公式保留原图」等方式处理；识别异常或低置信度的页面会保留原图并标记为待复核，不会编造内容。

**8. 题目拆分准确吗？支持哪些学科/题型？**
拆分使用本地规则（题号、题型、选项、分值等）完成，不调用 AI，也不把某门课（如大学物理）的格式当作通用标准。内置常见题型：选择、填空、判断、计算、简答、论述、证明、名词解释、案例分析、阅读理解、翻译、写作、综合、辨析等，并支持在编辑时**自定义新题型**。对格式规整的试卷效果较好，但仍可能**漏拆**（题号被 OCR 漏识别）、**多拆**（公式/图片区域被当成题号）或**选项/分值识别不完整**；英文试卷的 `Part/Section` 标题、特殊排版等可能识别为「未知」，会标记「待复核」并保留原题图片供人工修改。同一 PDF 若含多套历年卷，每套卷内题号会重复，属于正常现象。

---

## 六、如何运行测试（可选）

在项目目录内执行（先确认已 `cd` 到项目目录）：

```bat
.venv\Scripts\python.exe tests\smoke_test.py   :: 核心逻辑测试（数据库 + 课程服务 + 校验）
.venv\Scripts\python.exe tests\test_app.py     :: 界面集成测试（需 Streamlit）
.venv\Scripts\python.exe tests\test_api_settings.py  :: API 设置与 AI 服务测试（模拟请求，不调用真实 API）
.venv\Scripts\python.exe tests\test_pdf_parse.py     :: PDF 提取与本地 OCR 测试（合成 PDF + 独立临时库）
.venv\Scripts\python.exe tests\test_question_split.py :: 题目拆分与结构化测试
.venv\Scripts\python.exe tests\test_generality.py     :: 多学科通用性测试（理工/医学/文科/经管/语言）
.venv\Scripts\python.exe tests\test_review_plan.py    :: 复习计划服务层测试（临时库 + Mock AI）
.venv\Scripts\python.exe tests\test_review_plan_ui.py :: 复习计划页面测试（临时库 + Mock AI）
.venv\Scripts\python.exe tests\test_ai_teaching.py    :: AI 教学服务层测试（临时库 + Mock）
.venv\Scripts\python.exe tests\test_ai_teaching_ui.py :: AI 教学页面测试（临时库 + Mock）
.venv\Scripts\python.exe tests\test_quick_memory.py   :: 考前速记服务层测试（临时库 + Mock）
.venv\Scripts\python.exe tests\test_quick_memory_ui.py :: 考前速记页面测试（临时库）
```

如需跑完整多页 OCR 验证（合成 PDF，几秒内完成，不产生费用）：
```bat
set RUN_FULL_OCR=1
.venv\Scripts\python.exe tests\test_pdf_parse.py
```

---

## 七、后续规划（暂未开放）

- 复杂数学公式识别（公式区域保留原图，不强行 OCR）
- 英文试卷 `Part / Section` 标题识别
- 考前速记：接入真实 AI 时经「API 设置」配置后即可在页面显式触发 AI 生成

（考情分析、AI 知识点识别、复习计划、AI 教学、考前速记均已实现；模拟试卷模块已按计划移除。）
