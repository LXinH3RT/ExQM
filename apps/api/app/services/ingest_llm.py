"""内置 LLM 拆解引擎：网页上传 PDF → 转图 → 视觉模型拆解 → 校验后返回 bundle。

与本地 Agent 模式共用 packages/schema 下的同一套 schema，产物可互换。
实验性功能：拆解结果一律进入待审核队列，确认前不进入组卷池。
"""
from __future__ import annotations

import base64
import json
import re

import httpx
from sqlalchemy.orm import Session

from ..models import Setting
from ..services.bundle_import import validate_bundle

PROVIDER_BASE: dict[str, str] = {
    "glm": "https://open.bigmodel.cn/api/paas/v4",
    "deepseek": "https://api.deepseek.com",
    "openai": "https://api.openai.com/v1",
}
DEFAULT_MODEL: dict[str, str] = {
    "glm": "glm-4v-plus",
    "deepseek": "deepseek-chat",
    "openai": "gpt-4o",
}
SYSTEM_PROMPT = """你是中小学试卷与教辅的拆解助手。用户会给出一份课本/教辅/试卷的页面图片和元信息，\
请把它们拆解成 JSON bundle（题目级，遵循 question-bundle 结构）：
{"schema_version":1,"book":{...},"source_textbook_title":"...","questions":[...]}
要求：
1. book 字段用用户提供的元信息补全。role 只有三档，判据是「这份文档是纲还是卷」：
   - "textbook"：官方教材，带完整目录单元（作为对纲标尺）
   - "paper"：有题号、按题计分的成卷（期中/期末/单元卷、试卷集、自编卷）
   - "misc"：其余一律散题（教辅、讲义、自制资料），不必再区分品类
2. 每道题独立拆出：stem 题干（图形用 ●▲★■○ 等符号在文本中表达）、options（选择题候选项，至少 2 个）、
   answer（参考答案，没有就留空字符串）、analysis（解析，若有）、q_type、difficulty(1很容易~5很难)、
   knowledge_points（**必填，至少 1 个**，名称尽量与同版本教材纲的单元知识点逐字一致）。
3. q_type **只能取这四类之一**：单选题、多选题、填空题、解答题。
   判据是「学生怎么作答」，不是卷面印的标题：
   - 单选题：四个选项中恰有一个正确
   - 多选题：选项中可能有多个正确（答案形如 ABD）
   - 填空题：题面留空、只需填一个结果。卷面印「口算」「判断」「默写」「填空」的归这里；
     卷面印「计算题」（计算下列各题、先化简再求值）的**也归这里**
   - 解答题：要写过程/成段作答。「应用题」「证明题」「作图题」「综合题」
     「阅读理解」「作文题」都归这里
   卷面若印了别的名称，把它写进 raw_q_type（例如 "综合题"），q_type 仍写四类之一。
   **不要输出这四类之外的 q_type**——旧写法（口算、判断、拼音、连线、作文题 等）
   已不再接受，会被导入前预检直接拒绝。
4. 教材范围内的题不加 scope_status；明确超纲/跨册的提优题加 scope_status="extension" 并写 scope_reason。
5. 题干或选项里**没有实质内容**（只剩占位符、空白或标点）的题不要输出——它会被服务端拒收。
6. 只输出 JSON 本体，不要 markdown 代码块，不要解释。"""


def get_settings(session: Session) -> dict:
    row = session.get(Setting, "llm")
    base = {"llm_provider": "glm", "llm_base_url": "", "llm_api_key": "",
            "llm_model": "", "max_pages": 30}
    if row:
        base.update(row.value or {})
    return base


def save_settings(session: Session, patch: dict) -> dict:
    current = get_settings(session)
    current.update({k: v for k, v in patch.items() if v is not None})
    row = session.get(Setting, "llm")
    if row is None:
        row = Setting(key="llm", value=current)
        session.add(row)
    else:
        row.value = current
    session.commit()
    return current


def pdf_to_images(data: bytes, max_pages: int = 30, zoom: float = 2.0) -> list[str]:
    """PDF 每页转 base64 PNG data_url。依赖 PyMuPDF，缺失时给出明确提示。"""
    try:
        import fitz  # PyMuPDF
    except ImportError as e:
        raise RuntimeError(
            "PDF 转图需要 PyMuPDF，但当前环境不可用。"
            "请执行 pip install pymupdf，或改用本地 Agent 拆解模式。"
        ) from e
    out: list[str] = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        for i in range(min(len(doc), max_pages)):
            page = doc.load_page(i)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
            b64 = base64.b64encode(pix.tobytes("png")).decode()
            out.append(f"data:image/png;base64,{b64}")
    return out


def _extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.S)
    if m:
        text = m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型未返回 JSON")
    return json.loads(text[start:end + 1])


def parse_pdf(session: Session, data: bytes, meta: dict) -> dict:
    """调视觉模型拆解 PDF，返回通过 schema 校验的 bundle（不入库，由调用方决定）。"""
    cfg = get_settings(session)
    if not cfg.get("llm_api_key"):
        raise RuntimeError("尚未配置 LLM API key，请先到『设置』页填写；或改用本地 Agent 拆解模式。")
    base_url = cfg.get("llm_base_url") or PROVIDER_BASE.get(cfg["llm_provider"], "")
    model = cfg.get("llm_model") or DEFAULT_MODEL.get(cfg["llm_provider"], "")
    if not base_url:
        raise RuntimeError("自定义供应商需要填写 base_url")

    pages = pdf_to_images(data, max_pages=int(cfg.get("max_pages", 30)))
    if not pages:
        raise ValueError("PDF 没有可读页面")

    user_content: list[dict] = [
        {"type": "text", "text": "元信息：" + json.dumps(meta, ensure_ascii=False)
         + "\n以下是每一页图片，请按系统提示拆解为题目级 bundle。"}
    ]
    for url in pages:
        user_content.append({"type": "image_url", "image_url": {"url": url}})

    resp = httpx.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {cfg['llm_api_key']}"},
        json={"model": model, "temperature": 0.1,
              "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                           {"role": "user", "content": user_content}]},
        timeout=300,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    bundle = _extract_json(content)
    if not bundle.get("book"):
        bundle["book"] = meta
    validate_bundle(bundle)  # 不过则抛 ValueError
    return bundle
