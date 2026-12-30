# -*- coding: utf-8 -*-
"""
Markdown + LaTeX 安全渲染工具。

Streamlit 原生 st.markdown 不支持行内公式，st.latex 只能渲染单个独立公式，
无法满足「行内公式 + 独立公式 + 多行推导 + 矩阵 + 分段函数」等教学排版需求。
因此这里用一个受控的 iframe（st.iframe）加载 KaTeX + marked 渲染 Markdown 与
$...$ / $$...$$ / \\begin{...} 公式。

安全约定（模型输出属于不可信内容）：
- 数学与 Markdown 在 Python 侧先做「公式占位保护」，避免 Markdown 反斜杠转义破坏 LaTeX；
- 正文经 marked 解析后，先过 DOMPurify 白名单消毒（剥离 <script>/事件属性/任意 HTML），
  再还原公式交给 KaTeX 渲染；KaTeX 输出本身是转义后的纯文本节点，不执行脚本；
- 模型返回的任何 HTML / JS 都不会被浏览器直接执行。

网络约定（国内环境友好）：
- KaTeX / marked / DOMPurify 通过「多 CDN 自动回退」加载（jsdelivr → unpkg →
  BootCDN → Staticfile），任一可用即可；全部不可用时以纯文本回退展示原文；
- 正文无公式时直接走原生 st.markdown，完全不依赖网络。
"""
import html as _html
import json
import re
import uuid

import streamlit as st

# KaTeX 各文件的基础路径（按顺序回退）
_KATEX_BASES = [
    "https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/",
    "https://unpkg.com/katex@0.16.11/dist/",
    "https://cdn.bootcdn.net/ajax/libs/KaTeX/0.16.11/",
    "https://cdn.staticfile.net/KaTeX/0.16.11/",
]
_MARKED_URLS = [
    "https://cdn.jsdelivr.net/npm/marked@12.0.2/marked.min.js",
    "https://unpkg.com/marked@12.0.2/marked.min.js",
    "https://cdn.bootcdn.net/ajax/libs/marked/12.0.2/marked.min.js",
    "https://cdn.staticfile.net/marked/12.0.2/marked.min.js",
]
_DOMPURIFY_URLS = [
    "https://cdn.jsdelivr.net/npm/dompurify@3.1.6/dist/purify.min.js",
    "https://unpkg.com/dompurify@3.1.6/dist/purify.min.js",
    "https://cdn.bootcdn.net/ajax/libs/dompurify/3.1.6/purify.min.js",
    "https://cdn.staticfile.net/dompurify/3.1.6/purify.min.js",
]

# 是否真的需要走 iframe（含公式/矩阵环境时才需要）
_HAS_MATH = re.compile(r"\$|\\begin\s*\{")
_ENV_BLOCK = re.compile(r"\\begin\s*\{([A-Za-z]+)\*?\}([\s\S]*?)\\end\s*\{\1\}")
_DISPLAY_BLOCK = re.compile(r"\$\$([\s\S]+?)\$\$")
_INLINE_BLOCK = re.compile(r"(?<!\\)\$([^$\n]+?)\$")

_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { --fg: #1f2937; --muted: #6b7280; }
  html, body { margin: 0; padding: 0; background: transparent; color: var(--fg); }
  body {
    font-family: -apple-system, "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 15.5px; line-height: 1.7; padding: 4px 2px;
    word-break: break-word;
  }
  #out p { margin: 0.45em 0; }
  #out h1, #out h2, #out h3, #out h4, #out h5, #out h6 {
    margin: 0.7em 0 0.35em; line-height: 1.35; font-weight: 650;
  }
  #out h4 { font-size: 1.02em; }
  #out ul, #out ol { margin: 0.4em 0; padding-left: 1.5em; }
  #out li { margin: 0.18em 0; }
  #out code {
    font-family: "SFMono-Regular", Consolas, "Liberation Mono", monospace;
    background: #f3f4f6; padding: 0.1em 0.4em; border-radius: 4px; font-size: 0.9em;
  }
  #out pre {
    background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 8px;
    padding: 0.7em 0.9em; overflow-x: auto; white-space: pre-wrap;
  }
  #out blockquote { border-left: 3px solid #d1d5db; margin: 0.5em 0; padding: 0.1em 0.9em; color: var(--muted); }
  #out table { border-collapse: collapse; margin: 0.6em 0; }
  #out th, #out td { border: 1px solid #e5e7eb; padding: 0.35em 0.6em; }
  .katex-display { overflow-x: auto; overflow-y: hidden; padding: 0.3em 0; }
  .katex { font-size: 1.06em; }
  #fallback { white-space: pre-wrap; font-family: Consolas, monospace; color: var(--muted); margin: 0; }
</style>
</head>
<body>
<div id="out"><pre id="fallback">__RAW_ESCAPED__</pre></div>
<script type="application/json" id="md-data">__MD_DATA__</script>
<script type="application/json" id="math-data">__MATH_DATA__</script>
<script type="application/json" id="cdn-katex-css">__KATEX_CSS_URLS__</script>
<script type="application/json" id="cdn-katex-js">__KATEX_JS_URLS__</script>
<script type="application/json" id="cdn-autorender">__AUTORENDER_URLS__</script>
<script type="application/json" id="cdn-marked">__MARKED_URLS__</script>
<script type="application/json" id="cdn-dompurify">__DOMPURIFY_URLS__</script>
<script>
(function () {
  function el(id) { return document.getElementById(id); }
  function urls(id) { return JSON.parse(el(id).textContent); }
  var protectedMd = JSON.parse(el('md-data').textContent);
  var entries = JSON.parse(el('math-data').textContent);

  function loadCss(list, done) {
    if (!list || !list.length) { done(); return; }
    var l = document.createElement('link');
    l.rel = 'stylesheet'; l.href = list[0];
    l.onload = done;
    l.onerror = function () { loadCss(list.slice(1), done); };
    document.head.appendChild(l);
  }
  function loadScript(list, done, fail) {
    if (!list || !list.length) { if (fail) fail(); return; }
    var s = document.createElement('script');
    s.src = list[0];
    s.onload = done;
    s.onerror = function () { loadScript(list.slice(1), done, fail); };
    document.head.appendChild(s);
  }

  function render() {
    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') { return; }
    var html = marked.parse(protectedMd);
    html = DOMPurify.sanitize(html);
    for (var i = 0; i < entries.length; i++) {
      var e = entries[i];
      var repl = e.display ? ('$$' + e.latex + '$$') : ('$' + e.latex + '$');
      html = html.split(e.token).join(repl);
    }
    el('out').innerHTML = html;
    if (typeof renderMathInElement !== 'undefined') {
      try {
        renderMathInElement(el('out'), {
          delimiters: [
            { left: '$$', right: '$$', display: true },
            { left: '$', right: '$', display: false }
          ],
          throwOnError: false,
          strict: false
        });
      } catch (e) { /* KaTeX 失败时保留纯文本 */ }
    }
  }

  var noop = function () {};
  loadCss(urls('cdn-katex-css'), function () {
    loadScript(urls('cdn-marked'), function () {
      loadScript(urls('cdn-dompurify'), function () {
        loadScript(urls('cdn-katex-js'), function () {
          loadScript(urls('cdn-autorender'), render, noop);
        }, noop);
      }, noop);
    }, noop);
  });
})();
</script>
</body>
</html>
"""


def _protect_math(md: str):
    """把 Markdown 中的数学段替换为安全占位 token，返回 (受保护正文, 条目列表)。

    条目：{"token": "...", "latex": "...", "display": bool}
    处理顺序：$$...$$（独立公式）→ \\begin{...}...\\end{...}（矩阵/对齐/分段等环境）
              → $...$（行内公式）。
    """
    entries = []
    salt = uuid.uuid4().hex[:6]

    def _token(i: int) -> str:
        # 纯字母数字 token，不会被 Markdown 当作强调/标题等特殊语法改写
        return f"QMTMATH{salt}X{i}QMT"

    def _place(body: str, display: bool, i: int) -> str:
        entries.append({"token": _token(i), "latex": body, "display": display})
        return entries[-1]["token"]

    counter = [0]

    def _repl_display(m):
        counter[0] += 1
        return _place(m.group(1), True, counter[0])

    def _repl_env(m):
        counter[0] += 1
        body = "\\begin{%s}%s\\end{%s}" % (m.group(1), m.group(2), m.group(1))
        return _place(body, True, counter[0])

    def _repl_inline(m):
        counter[0] += 1
        return _place(m.group(1), False, counter[0])

    # 1) $$...$$ 独立公式
    protected = _DISPLAY_BLOCK.sub(_repl_display, md)
    # 2) 裸 \begin{env}...\end{env} 环境（矩阵/分段/多行推导）
    protected = _ENV_BLOCK.sub(_repl_env, protected)
    # 3) $...$ 行内公式
    protected = _INLINE_BLOCK.sub(_repl_inline, protected)
    return protected, entries


def has_math(text) -> bool:
    """判断文本是否包含需要 KaTeX 渲染的公式/环境。"""
    return bool(_HAS_MATH.search(str(text or "")))


def build_html(md: str) -> str:
    """生成完整的 iframe HTML 文档（含公式占位、CDN 回退加载与安全渲染脚本）。

    独立为纯函数，便于单元测试与离线生成检查；_render_with_katex 仅调用它。
    """
    protected, entries = _protect_math(md)
    katex_css = [base + "katex.min.css" for base in _KATEX_BASES]
    katex_js = [base + "katex.min.js" for base in _KATEX_BASES]
    autorender = [base + "contrib/auto-render.min.js" for base in _KATEX_BASES]

    def _js(value):
        return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")

    return (
        _HTML_TEMPLATE
        .replace("__MD_DATA__", _js(protected))
        .replace("__MATH_DATA__", _js(entries))
        .replace("__RAW_ESCAPED__", _html.escape(md))
        .replace("__KATEX_CSS_URLS__", _js(katex_css))
        .replace("__KATEX_JS_URLS__", _js(katex_js))
        .replace("__AUTORENDER_URLS__", _js(autorender))
        .replace("__MARKED_URLS__", _js(_MARKED_URLS))
        .replace("__DOMPURIFY_URLS__", _js(_DOMPURIFY_URLS))
    )


def _render_with_katex(md: str) -> None:
    # st.iframe 对 HTML 字符串默认 height="content"，按内容自动高度；在隔离 iframe 中执行 JS。
    st.iframe(build_html(md))


def render_markdown(text, *, unsafe_html: bool = False) -> None:
    """渲染一段 Markdown（可含 $...$ / $$...$$ / \\begin{...} LaTeX）。

    - 无公式时直接用原生 st.markdown（离线、更快）；
    - 含公式时走 KaTeX iframe；
    - 无论哪种路径，都不会执行模型返回的 HTML / 脚本。
    """
    value = str(text or "")
    if not value.strip():
        return
    if has_math(value):
        _render_with_katex(value)
    else:
        st.markdown(value)


def render_plain_text(text) -> None:
    """以纯文本方式安全展示不可信内容（异常回退用），不解析 Markdown/HTML。"""
    st.markdown("```\n" + str(text or "") + "\n```")
