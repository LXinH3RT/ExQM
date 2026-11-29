"""bundle 图片路径穿越与大小限制的回归测试。

攻击面：`images[].path` 可以是绝对路径或含 `../` 的相对路径。
导入时会把那个文件**读出来复制进图库**，而图库由 `/api/images/...`
提供下载——于是能读走宿主机上任意 `.png`/`.jpg`。
（扩展名白名单意外挡住了 `.ini`/`.db` 这类，但挡不住宿主机上的任何图片。）

修法三条，缺一不可：
1. `resolve()` 后要求 `is_relative_to(source_dir)`。只做字符串前缀比较
   会被 `src_evil/` 这类同前缀兄弟目录绕过；不 `resolve()` 则放过符号链接。
2. `source_dir is None`（API 投递）时**一律不读盘**。旧代码在这里
   `p.exists()` 为真就 `read_bytes()`，cwd 下同名文件会被读走。
3. 单图大小上限 `MAX_IMAGE_BYTES`（配置项早就有，此前没人用）。

顺带修了 `book_key`：它来自 bundle 的 `book.title`，`"."` 与 `".."`
能通过原来的字符类，`images/..` 会落到图库根目录。
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-path-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402

import app.config as cfg  # noqa: E402
from app.services import bundle_import as bi  # noqa: E402

PNG_HEAD = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    """每个用例独立的 src / sibling / library，互不干扰。"""
    src = tmp_path / "src"
    sibling = tmp_path / "src_evil"          # 与 src 同前缀的兄弟目录
    lib = tmp_path / "lib"
    for d in (src, sibling, lib):
        d.mkdir(parents=True)
    monkeypatch.setattr(cfg, "LIBRARY_DIR", lib)
    monkeypatch.setattr(bi, "LIBRARY_DIR", lib)
    (src / "good.png").write_bytes(PNG_HEAD + b"good")
    (src / "sub").mkdir()
    (src / "sub" / "nested.png").write_bytes(PNG_HEAD + b"nested")
    (sibling / "leak.png").write_bytes(b"SIBLING-SECRET")
    (tmp_path / "outside.png").write_bytes(b"OUTSIDE-SECRET")
    return {"src": src, "sibling": sibling, "lib": lib, "tmp": tmp_path}


def _saved(kw):
    return bi._save_image("测试卷", 0, kw, None)


# ---------------------------------------------------------- 绝对路径

def test_absolute_path_outside_is_rejected(_dirs):
    """绝对路径不得读取。

    `Path` 的 `/` 运算遇到绝对路径会**直接丢弃左边**，所以旧代码的
    `source_dir / p` 实际上返回的就是那个绝对路径本身。
    """
    target = (_dirs["tmp"] / "outside.png").resolve()
    with pytest.raises(ValueError) as e:
        bi._save_image("测试卷", 0, {"path": str(target)}, _dirs["src"])
    assert "导入目录之外" in str(e.value)


def test_system_file_absolute_path_is_rejected(_dirs):
    with pytest.raises(ValueError):
        bi._save_image("测试卷", 0, {"path": r"C:\Windows\win.ini"}, _dirs["src"])


# ---------------------------------------------------------- 相对路径穿越

@pytest.mark.parametrize("raw", [
    "../outside.png",
    "../../outside.png",
    "sub/../../outside.png",
    "a/../../outside.png",
])
def test_relative_traversal_is_rejected(_dirs, raw):
    with pytest.raises(ValueError) as e:
        bi._save_image("测试卷", 0, {"path": raw}, _dirs["src"])
    assert "导入目录之外" in str(e.value)


def test_sibling_dir_with_same_prefix_is_rejected(_dirs):
    """`../src_evil/leak.png` 必须被拒。

    这条专打「用字符串前缀比较」的写法：`src` 是 `src_evil` 的前缀，
    只比字符串会误判成「在里面」。正确判据是 path 语义级的 is_relative_to。
    """
    with pytest.raises(ValueError):
        bi._save_image("测试卷", 0, {"path": "../src_evil/leak.png"}, _dirs["src"])


def test_windows_trailing_dot_space_cannot_escape(_dirs):
    """Windows 会静默去掉尾部的空格与点。

    `".. "` 规范化后就是 `".."`（跳到父目录）。若校验发生在规范化之前，
    这个写法能绕过。resolve() 先做归一，所以拦得住。
    """
    for raw in (".. ", ".. .", "... "):
        with pytest.raises(ValueError):
            bi._save_image("测试卷", 0, {"path": raw}, _dirs["src"])


def test_trailing_dot_on_legit_file_still_works(_dirs):
    """`good.png. .` 规范化后是 `good.png`，仍在目录内，应当放行。

    收紧不能把正常文件误伤——这条与上一条是一对。
    """
    out = bi._save_image("测试卷", 0, {"path": "good.png. ."}, _dirs["src"])
    assert out["path"].endswith(".png")


# ---------------------------------------------------------- source_dir=None

def test_api_import_never_reads_from_disk(_dirs, monkeypatch):
    """source_dir=None（API 投递）时，`path` 一律原样保留、不读文件。

    旧代码 `if p.exists() and source_dir is not None` 虽然挡住了，
    但分支结构让「cwd 下同名文件」在别的调用形态下仍有风险。
    现在这条路径**显式不碰文件系统**。
    """
    name = "outside.png"
    out = _saved({"path": name})
    assert out["path"] == name, "应原样保留"
    leaked = [f.name for f in _dirs["lib"].rglob("*")
              if f.is_file() and b"OUTSIDE-SECRET" in f.read_bytes()]
    assert not leaked, f"cwd 文件被复制进图库：{leaked}"


def test_resolve_helper_rejects_none_source_dir(_dirs):
    with pytest.raises(ValueError) as e:
        bi._resolve_source_image("a.png", 0, None)
    assert "没有基准目录" in str(e.value)


# ---------------------------------------------------------- 大小限制

def test_data_url_over_limit_is_rejected(_dirs):
    """单图上限。没有它，一份 bundle 能用巨大图片把进程撑爆。"""
    limit = cfg.MAX_IMAGE_BYTES
    raw = PNG_HEAD + b"0" * (limit + 1)
    payload = "data:image/png;base64," + base64.b64encode(raw).decode()
    with pytest.raises(ValueError) as e:
        bi._save_image("测试卷", 0, {"data_url": payload}, None)
    assert "超过单图上限" in str(e.value)


def test_data_url_at_limit_is_accepted(_dirs):
    """恰好等于上限应通过——边界不能写反。"""
    limit = cfg.MAX_IMAGE_BYTES
    raw = PNG_HEAD + b"0" * (limit - len(PNG_HEAD))
    assert len(raw) == limit
    payload = "data:image/png;base64," + base64.b64encode(raw).decode()
    out = bi._save_image("测试卷", 0, {"data_url": payload}, None)
    assert out["path"].endswith(".png")


def test_path_branch_over_limit_is_rejected(_dirs):
    big = _dirs["src"] / "big.png"
    big.write_bytes(PNG_HEAD + b"0" * cfg.MAX_IMAGE_BYTES)
    with pytest.raises(ValueError) as e:
        bi._save_image("测试卷", 0, {"path": "big.png"}, _dirs["src"])
    assert "超过单图上限" in str(e.value)


def test_size_checked_before_reading(_dirs):
    """先用 stat 判大小，再读内容。

    否则一个 10 GB 的文件会先被 `read_bytes()` 读进内存才被拒——
    那时进程已经崩了。
    """
    big = _dirs["src"] / "huge.png"
    big.write_bytes(PNG_HEAD)          # 内容很小
    # 伪造一个「看起来很大」的 stat 结果，确认校验用的是 stat 而非 len(bytes)
    real_stat = Path.stat

    class FakeStat:
        st_size = cfg.MAX_IMAGE_BYTES + 1

        def __getattr__(self, name):
            return getattr(real_stat(big), name)

    def fake_stat(self, *a, **kw):
        if self.name == "huge.png":
            return FakeStat()
        return real_stat(self, *a, **kw)

    Path.stat = fake_stat
    try:
        with pytest.raises(ValueError) as e:
            bi._save_image("测试卷", 0, {"path": "huge.png"}, _dirs["src"])
        assert "超过单图上限" in str(e.value)
    finally:
        Path.stat = real_stat


# ---------------------------------------------------------- book_key

@pytest.mark.parametrize("title", ["..", ".", "...", " ", ""])
def test_book_key_cannot_escape_library(_dirs, title):
    """`book.title` 是用户可控字段，`"."`/`".."` 不能让它跳出 images/。

    原来的字符类 `[\\\\/:*?"<>| ]` 不含点，`".."` 原样通过，
    `Path("images") / ".."` 会落到图库根目录。
    """
    out = bi._save_image(title, 0, {
        "data_url": "data:image/png;base64," + base64.b64encode(
            PNG_HEAD + b"x").decode()}, None)
    assert ".." not in out["path"], out["path"]
    assert out["path"].startswith("images/"), out["path"]
    # 落盘位置也必须在 lib/images 之内
    actual = (_dirs["lib"] / out["path"]).resolve()
    assert actual.is_relative_to((_dirs["lib"] / "images").resolve()), actual


# ---------------------------------------------------------- 正常路径不受影响

def test_normal_relative_path_still_works(_dirs):
    out = bi._save_image("测试卷", 0, {"path": "good.png"}, _dirs["src"])
    assert out["path"].endswith(".png")
    assert "测试卷" in out["path"]


def test_nested_relative_path_still_works(_dirs):
    out = bi._save_image("测试卷", 0, {"path": "sub/nested.png"}, _dirs["src"])
    assert out["path"].endswith(".png")


def test_dot_slash_prefix_still_works(_dirs):
    out = bi._save_image("测试卷", 0, {"path": "./good.png"}, _dirs["src"])
    assert out["path"].endswith(".png")


def test_missing_file_is_reported_clearly(_dirs):
    """文件不存在要给出明确报错，而不是静默保留一个坏路径。

    旧代码在「文件不存在」时把原始字符串塞进 images，
    结果是一道带坏图的题在界面上静默显示破图。
    """
    with pytest.raises(ValueError) as e:
        bi._save_image("测试卷", 0, {"path": "nope.png"}, _dirs["src"])
    assert "不存在" in str(e.value)
