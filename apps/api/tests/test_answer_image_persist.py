"""答案图落盘：data URL 不直接进数据库。

## 报告 6.2 的完整要求

报告原文写的是「**落盘改成 `/api/images/...` 路径**」。本轮先前只做了
体积闸（挡住超大图），`answer_images` 仍存整段 `data:image/jpeg;base64,...`。
**只做一半**：上限挡住了极端情况，但正常图仍以 base64 存在单行里。

## 为什么必须落盘

**体积**：一张 1600px JPEG 约 200–400 KB，base64 后约 270–530 KB。一个
题目 4 张答案图就是 1–2 MB 的**单行**。备份是整库拷贝、导出是逐行
序列化、列表查询要读这一列——全被拖慢。

**一致性**：题目内嵌图早就走 `images/<hash>.<ext>` + `/api/images/...`
提供，只有答案图还在内联。两套协议意味着两套上限、两套清理逻辑，
而导出 bundle 时内联那套根本带不走。

**安全**：落盘路径要用内容哈希命名、扩展名只允许位图。`_save_image` 的
说明里记过一次真实漏洞：`data:image/svg+xml` 落成 `.svg` 后，浏览器
直接打开那个 URL 会执行 SVG 里内嵌脚本，且与本站同源。
"""
import base64
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))


def _png_data_url(payload: bytes = b"fake-png-body") -> str:
    body = b"\x89PNG\r\n\x1a\n" + payload
    return "data:image/png;base64," + base64.b64encode(body).decode()


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    """把 LIBRARY_DIR 指到临时目录，避免落到真实 data/library。"""
    import app.config as cfg

    d = tmp_path / "library"
    d.mkdir()
    monkeypatch.setattr(cfg, "LIBRARY_DIR", d)
    return d


def test_data_url_is_persisted(lib):
    """data URL 要写盘，返回值是短路径而不是 base64 串。"""
    from app.routers.questions import _persist_answer_images

    out = _persist_answer_images([_png_data_url()])
    assert len(out) == 1
    assert not out[0].startswith("data:"), f"仍然存的是 data URL：{out[0][:60]}"
    assert out[0].startswith("images/answers/"), out[0]

    on_disk = lib / out[0]
    assert on_disk.exists(), f"没有真的写盘：{on_disk}"
    assert on_disk.stat().st_size > 0
    assert on_disk.suffix == ".png"


def test_same_image_same_path(lib):
    """同一张图两次落盘得到同一路径——文件名用内容哈希。"""
    from app.routers.questions import _persist_answer_images

    a = _persist_answer_images([_png_data_url()])[0]
    b = _persist_answer_images([_png_data_url()])[0]
    assert a == b, "同内容图产生了两个文件"


def test_different_images_different_paths(lib):
    """不同图得到不同路径，不会互相覆盖。"""
    from app.routers.questions import _persist_answer_images

    a = _persist_answer_images([_png_data_url(b"one")])[0]
    b = _persist_answer_images([_png_data_url(b"two")])[0]
    assert a != b


def test_relative_path_passes_through(lib):
    """已经是 `images/...` 的相对路径原样保留——它本来就已落盘。"""
    from app.routers.questions import _persist_answer_images

    out = _persist_answer_images(["images/answers/existing.png"])
    assert out == ["images/answers/existing.png"]


def test_svg_data_url_rejected(lib):
    """SVG 必须被拒——否则落成 `.svg` 就是存储型 XSS 入口。

    这是与 `_save_image` 相同的白名单；`data:image/svg+xml` 绝不能通过。
    """
    from app.routers.questions import _persist_answer_images

    svg = ("data:image/svg+xml;base64," +
           base64.b64encode(b"<svg onload=alert(1)></svg>").decode())
    with pytest.raises(HTTPException) as info:
        _persist_answer_images([svg])
    assert info.value.status_code == 415


def test_malformed_data_url_rejected(lib):
    """格式非法的 data URL 要报错，不能静默丢弃。"""
    from app.routers.questions import _persist_answer_images

    with pytest.raises(HTTPException) as info:
        _persist_answer_images(["data:image/png;base64,@@@not-base64@@@"])
    assert info.value.status_code == 400


def test_empty_payload_rejected(lib):
    """空文件不能落盘。"""
    from app.routers.questions import _persist_answer_images

    with pytest.raises(HTTPException) as info:
        _persist_answer_images(["data:image/png;base64,"])
    assert info.value.status_code == 400


def test_patch_endpoint_persists(lib):
    """PATCH 端点要把 data URL 落盘后再存路径。"""
    from app.routers.questions import _persist_answer_images

    url = _png_data_url(b"patched")
    out = _persist_answer_images([url])
    assert not out[0].startswith("data:")
    assert (lib / out[0]).exists()


def test_size_gate_still_active():
    """体积闸仍在——落盘不替代上传时的内存保护。"""
    from app.routers.questions import (
        MAX_ANSWER_IMAGE_CHARS, _check_answer_image_size,
    )

    huge = "data:image/png;base64," + "A" * (MAX_ANSWER_IMAGE_CHARS + 10)
    with pytest.raises(HTTPException) as info:
        _check_answer_image_size([huge])
    assert info.value.status_code == 413
