"""WMF 渲染缓存必须按内容隔离，不能跨文档串图。

## 缺陷

`_render_preview` 原先用 zip 内路径做缓存键。Word 给媒体的默认命名是
`word/media/image1.wmf`——**每份文档都叫这个名字**，而缓存是模块级、
跨调用存活的。于是批量拆解时第二份起的公式图直接命中第一份的缓存：

    文档 A 的 image1.wmf → 渲染成 PNG_A
    文档 B 的 image1.wmf → 命中缓存，返回 PNG_A（张冠李戴）

单份调试完全看不出来，只有连跑多份才会错。这是最难发现的一类缺陷：
产物结构完全合法，只是内容错了。

## 这一组怎么测

构造两个 zip，都含 `word/media/image1.wmf` 但**内容不同**，先后调用
`_render_preview`，断言返回值不同（或至少不是同一个对象引用）。
"""
import io
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from docx_to_bundle import _render_cache, _render_preview, reset_render_cache  # noqa: E402


class FakeWmf:
    """够 `zipfile` 用即可：不需要是真的 WMF，缓存键只看字节。"""

    def __init__(self, payload: bytes):
        self.payload = payload

    def to_zip(self, entry: str = "word/media/image1.wmf") -> zipfile.ZipFile:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(entry, self.payload)
        buf.seek(0)
        return zipfile.ZipFile(buf)


def test_same_path_different_content_not_shared():
    r"""两个文档都有 `word/media/image1.wmf`，内容不同 → 必须各自缓存。

    这是缺陷的正面复现：修之前用路径做键，第二个会直接命中第一个的条目，
    于是 B 文档拿到 A 文档的公式图。断言两条内容哈希**都**在缓存里。
    """
    reset_render_cache()

    payload_a = b"WMF-CONTENT-A" * 20
    payload_b = b"WMF-CONTENT-B" * 20
    key_a = hashlib_key(payload_a)
    key_b = hashlib_key(payload_b)

    _render_preview(FakeWmf(payload_a).to_zip(), "word/media/image1.wmf")
    _render_preview(FakeWmf(payload_b).to_zip(), "word/media/image1.wmf")

    assert key_a in _render_cache, "第一份的内容没进缓存"
    assert key_b in _render_cache, "第二份的内容被第一份的缓存吞掉了"
    assert key_a != key_b


def test_cache_key_is_content_hash():
    """缓存键应是内容哈希，不是路径。

    直接检查键的形态：路径形式的键（含 `/`）说明回退了旧实现。
    """
    reset_render_cache()
    payload = b"UNIQUE-CONTENT-FOR-KEY-CHECK" * 10
    z = FakeWmf(payload).to_zip()
    _render_preview(z, "word/media/image1.wmf")

    assert _render_cache, "缓存没写入"
    for key in _render_cache:
        assert "/" not in key, f"缓存键看起来是路径而不是哈希：{key}"


def test_same_content_is_cached():
    """内容相同的两份文档应命中同一条缓存（去重才是缓存的意义）。"""
    reset_render_cache()
    payload = b"IDENTICAL-CONTENT" * 30

    _render_preview(FakeWmf(payload).to_zip(), "word/media/image1.wmf")
    first = dict(_render_cache)

    _render_preview(FakeWmf(payload).to_zip("word/media/image2.wmf"),
                    "word/media/image2.wmf")

    assert _render_cache.keys() == first.keys(), "相同内容产生了新缓存条目"


def test_missing_entry_returns_none_without_caching():
    """读不到的条目返回 None，且不该留下脏缓存。"""
    reset_render_cache()
    z = FakeWmf(b"x").to_zip()
    assert _render_preview(z, "word/media/nonexistent.wmf") is None
    assert not _render_cache, f"读失败不该缓存：{_render_cache}"


def test_reset_clears_cache():
    """`reset_render_cache()` 要真的清空，供每批拆解前调用。"""
    reset_render_cache()
    _render_preview(FakeWmf(b"PAYLOAD" * 10).to_zip(), "word/media/image1.wmf")
    reset_render_cache()
    assert _render_cache == {}


def hashlib_key(raw: bytes) -> str:
    import hashlib

    return hashlib.sha256(raw).hexdigest()[:16]
