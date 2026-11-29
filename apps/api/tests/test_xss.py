"""同源存储型 XSS 的回归测试。

两条独立的注入链，都指向同一后果：**在本站同源下执行任意 JS**。
同源意味着脚本能读走题库、设置，还能用受害者身份调所有写接口。

链 A：上传的 SVG 被当文档执行
    bundle images[].data_url = "data:image/svg;base64,<含 <script> 的 SVG>"
    → `_save_image` 用 `data:image/(\\w+)` 取扩展名，`svg` 合法
    → 落盘 `<hash>.svg`
    → `GET /api/images/...` 由 FileResponse 按扩展名推断成 image/svg+xml
    → 浏览器渲染 SVG 时执行内嵌脚本
    实测确认过：alert 弹出 `document.domain`，contentType 就是 image/svg+xml。

链 B：stem_html 里的 `<img src="data:image/svg+xml;...">`
    清洗器的 `_img_filter` 早先**定义了却从未接上 bleach**——因为 bleach 6.x
    的 `attributes` 字典形式里，可调用对象根本不会被调用（源码走的是
    `attr in attr_val`，对字典做成员检查）。于是带 svg data URI 的 img 原样通过。

修法是三道独立的闸门，任何一道单独失效都不至于重新开门：
    1. 导入端只允许位图扩展名（白名单，不是黑名单）
    2. /api/images 按扩展名强制 MIME + nosniff + 非白名单按附件下发
    3. stem_html 清洗器真正接上 img/src 取值检查
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-xss-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import LIBRARY_DIR  # noqa: E402
from app.main import app  # noqa: E402
from app.services import bundle_import  # noqa: E402
from app.services.sanitize import sanitize_stem_html  # noqa: E402

SVG_PAYLOAD = b'<svg xmlns="http://www.w3.org/2000/svg">' \
              b'<script>alert(document.domain)</script></svg>'


@pytest.fixture(autouse=True)
def _fresh_library():
    """每个用例用独立的 library 目录，避免互相看到对方落的图。"""
    import app.config as cfg

    lib = Path(tempfile.mkdtemp(prefix="lib-", dir=_TMP))
    old = cfg.LIBRARY_DIR
    cfg.LIBRARY_DIR = lib
    bundle_import.LIBRARY_DIR = lib
    import app.routers.meta as meta_mod

    old_meta = meta_mod.LIBRARY_DIR
    meta_mod.LIBRARY_DIR = lib
    yield lib
    cfg.LIBRARY_DIR = old
    bundle_import.LIBRARY_DIR = old
    meta_mod.LIBRARY_DIR = old_meta


# ---------------------------------------------------------- 链 A：图片扩展名

def test_svg_data_url_is_rejected():
    """`data:image/svg` 必须在导入阶段就被拒。

    这是链 A 的起点。放开它等于允许任何能调导入接口的人
    在本站同源下执行任意 JS。
    """
    item = {"data_url": "data:image/svg;base64," + base64.b64encode(SVG_PAYLOAD).decode()}
    with pytest.raises(ValueError) as e:
        bundle_import._save_image("测试卷", 0, item, None)
    assert "不被接受" in str(e.value)


@pytest.mark.parametrize("mime", ["html", "xhtml", "svg+xml", "xml", "txt", "pdf"])
def test_non_image_mimes_are_rejected(mime):
    item = {"data_url": f"data:image/{mime};base64,AAAA"}
    with pytest.raises(ValueError):
        bundle_import._save_image("测试卷", 0, item, None)


@pytest.mark.parametrize("mime,ext", [
    ("png", "png"), ("jpeg", "jpg"), ("jpg", "jpg"), ("gif", "gif"), ("webp", "webp"),
])
def test_bitmap_data_urls_are_accepted(mime, ext):
    """四种位图必须照常通过，否则拆解链路会被误伤。"""
    item = {"data_url": f"data:image/{mime};base64,AAAA"}
    out = bundle_import._save_image("测试卷", 0, item, None)
    assert out["path"].endswith("." + ext), out["path"]


def test_svg_file_by_path_is_rejected(tmp_path):
    """走 `path` 分支的 .svg 也要拒。

    这条容易被漏掉：`data_url` 那条修好了，但「本地已有文件」这条路
    会把源目录里的 .svg 原样拷进 library，一样被同源提供。
    """
    src = tmp_path / "evil.svg"
    src.write_bytes(SVG_PAYLOAD)
    with pytest.raises(ValueError) as e:
        bundle_import._save_image("测试卷", 0, {"path": str(src)}, tmp_path)
    assert "位图格式" in str(e.value)


# ---------------------------------------------------------- /api/images 的 MIME

@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def db_ready():
    """PATCH 用例需要真实的表结构。"""
    from app.db import Base, engine, init_db

    Base.metadata.drop_all(engine)
    init_db()
    yield


def _put_file(lib: Path, name: str, raw: bytes) -> str:
    d = lib / "images" / "probe"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(raw)
    return f"images/probe/{name}"


def test_svg_served_as_attachment_not_rendered(client, _fresh_library):
    """库里**已存在**的 .svg 也不得被当文档渲染。

    导入端虽然已经不收 svg 了，但：
    - 库里可能有修复前落下的历史文件；
    - 有人可以直接往 data/library 里塞东西。
    所以出站这一侧必须独立再挡一次，不能只靠入站。
    """
    rel = _put_file(_fresh_library, "evil.svg", SVG_PAYLOAD)
    r = client.get(f"/api/images/{rel}")
    assert r.status_code == 200
    ctype = r.headers["content-type"]
    assert "svg" not in ctype, f"绝不能是 svg 类型：{ctype}"
    assert ctype == "application/octet-stream", ctype
    # 当附件下发，浏览器只下载、不当页面打开
    assert "attachment" in r.headers.get("content-disposition", "")


@pytest.mark.parametrize("name,ctype", [
    ("a.png", "image/png"),
    ("a.jpg", "image/jpeg"),
    ("a.jpeg", "image/jpeg"),
    ("a.gif", "image/gif"),
    ("a.webp", "image/webp"),
])
def test_bitmap_gets_correct_mime(client, _fresh_library, name, ctype):
    rel = _put_file(_fresh_library, name, b"\x89PNG\r\n\x1a\n")
    r = client.get(f"/api/images/{rel}")
    assert r.status_code == 200
    assert r.headers["content-type"] == ctype


def test_images_always_send_nosniff(client, _fresh_library):
    """`nosniff` 是「服务器给错类型」时的最后一道保险，必须每个响应都带。"""
    for name in ("a.png", "evil.svg"):
        rel = _put_file(_fresh_library, name, b"x")
        r = client.get(f"/api/images/{rel}")
        assert r.headers.get("x-content-type-options") == "nosniff", name


def test_html_file_served_as_attachment(client, _fresh_library):
    rel = _put_file(_fresh_library, "evil.html", b"<script>alert(1)</script>")
    r = client.get(f"/api/images/{rel}")
    assert "html" not in r.headers["content-type"]
    assert "attachment" in r.headers.get("content-disposition", "")


def test_mime_map_has_no_executable_types():
    """白名单只放位图。这条防的是「日后有人加个 svg 进来图省事」。"""
    from app.routers.meta import _IMAGE_EXT_TO_MIME

    for ext, mime in _IMAGE_EXT_TO_MIME.items():
        assert mime.startswith("image/"), (ext, mime)
        assert mime in ("image/png", "image/jpeg", "image/gif", "image/webp"), (ext, mime)
        assert "svg" not in mime and "html" not in mime


# ---------------------------------------------------------- 链 B：stem_html 清洗

@pytest.mark.parametrize("payload,forbidden", [
    ('<p>ok</p><script>alert(1)</script>', "script"),
    ('<img src=x onerror=alert(1)>', "onerror"),
    ('<img src="data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=">', "data:image/svg"),
    ('<img src="data:text/html;base64,PHA+PC9wPg==">', "data:text/html"),
    ('<img src="javascript:alert(1)">', "javascript:"),
    ('<svg><script>alert(1)</script></svg>', "script"),
    ('<svg><foreignObject></foreignObject></svg>', "foreignobject"),
    ('<iframe src="javascript:alert(1)"></iframe>', "iframe"),
    ('<object data="x"></object>', "object"),
    ('<p style="background:url(javascript:alert(1))">x</p>', "javascript:"),
])
def test_sanitizer_blocks_xss(payload, forbidden):
    out = (sanitize_stem_html(payload) or "").lower()
    assert forbidden not in out, out


def test_img_src_filter_is_actually_wired():
    """`_img_filter` 必须真的被调用。

    这条是针对那个真实缺陷的回归：bleach 6.x 的 `attributes` 写成
    `{"img": {"src": 可调用}}` 时，可调用**永远不会被调用**，
    因为源码走的是 `attr in attr_val`（对字典做成员检查）。
    表面上看「接了过滤器」，实际上什么也没挡。
    """
    out = sanitize_stem_html('<img src="data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=">')
    assert "svg" not in (out or "").lower(), f"过滤器没生效：{out}"


@pytest.mark.parametrize("src", [
    "data:image/png;base64,iVBORw0KGgo=",
    "data:image/jpeg;base64,AAAA",
    "data:image/gif;base64,AAAA",
    "data:image/webp;base64,AAAA",
    "/api/images/images/某卷/abc.png",
    "https://example.com/a.png",
])
def test_legitimate_image_sources_survive(src):
    """合法来源必须保留，否则清洗会把正常题图一起吃掉。"""
    out = sanitize_stem_html(f'<img src="{src}">') or ""
    assert src in out, out


def test_katex_output_survives_sanitizing():
    """KaTeX 的输出必须完整留下。

    收紧清洗器最容易犯的错就是把公式排版吃掉——那些 style 属性是
    height/top/margin-* 之类的几何定位值，禁掉它们分式和上下标会全部错位。
    """
    katex_like = (
        '<span class="katex"><span class="katex-mathml">'
        '<math xmlns="http://www.w3.org/1998/Math/MathML"><semantics>'
        '<mrow><mi>x</mi><mo>+</mo><mn>1</mn></mrow>'
        '<annotation encoding="application/x-tex">x+1</annotation>'
        '</semantics></math></span>'
        '<span class="katex-html" aria-hidden="true">'
        '<span class="base" style="height:0.8em;vertical-align:-0.1em;">'
        '<span class="mord mathnormal">x</span>'
        '<span class="mspace" style="margin-right:0.2em;"></span>'
        '<span class="mord">+</span><span class="mord">1</span>'
        '</span></span></span>'
    )
    out = sanitize_stem_html(katex_like) or ""
    for token in ('class="katex"', "<math", "<mi>x</mi>", "annotation",
                  "height:0.8em", "margin-right:0.2em", "katex-html"):
        assert token in out, f"清洗吃掉了 {token}：{out}"


def test_katex_svg_survives():
    out = sanitize_stem_html('<svg><path d="M0 0 L10 10"/></svg>') or ""
    assert "<svg" in out and "path" in out, out


# ---------------------------------------------------------- PATCH 入口

def _seed_one_question():
    """用导入链路造一道真题。

    手工构造 Question(...) 会漏必填字段（上一版就是踩了
    NOT NULL 约束），走 import_bundle 与生产路径一致，也顺便验证
    导入端本身没被清洗改动影响。
    """
    from app.db import SessionLocal
    from app.models import Question

    bundle = {
        "schema_version": 1,
        "book": {"role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
                 "publisher": "人教版", "edition_year": 2025,
                 "title": "XSS 测试卷", "source_file": "x.pdf"},
        "questions": [{
            "stem": "占位题面", "q_type": "填空题", "difficulty": 2,
            "knowledge_points": ["全等三角形"], "question_no": "1",
        }],
    }
    with SessionLocal() as db:
        bundle_import.import_bundle(db, bundle)
        db.commit()
        return db.scalar(select_one_question_id())


def select_one_question_id():
    from sqlalchemy import select

    from app.models import Question

    return select(Question.id)


def test_patch_stem_html_is_sanitized(client, db_ready):
    """PATCH 也是外部输入入口，必须与导入路径同样清洗。

    否则它会成为「绕过服务端清洗的第二入口」：恶意 HTML 原样进库，
    再经打印视图与 PDF 渲染（pdf_render 里 stem_html 是不转义直插的）。
    """
    qid = _seed_one_question()
    r = client.patch(f"/api/questions/{qid}", json={
        "stem_html": '<p>正常</p><script>alert(1)</script>'
                     '<img src="data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=">'})
    assert r.status_code == 200, r.text
    stored = r.json().get("stem_html") or ""
    assert "script" not in stored.lower(), stored
    assert "data:image/svg" not in stored.lower(), stored
    assert "正常" in stored


def test_patch_keeps_legit_stem_html(client, db_ready):
    qid = _seed_one_question()
    html = '<p>求 <span class="katex" style="height:1em">x</span> 的值</p>'
    r = client.patch(f"/api/questions/{qid}", json={"stem_html": html})
    assert r.status_code == 200
    assert "katex" in (r.json().get("stem_html") or "")
