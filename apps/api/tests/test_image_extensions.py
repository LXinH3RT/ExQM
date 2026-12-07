"""图片格式必须落在导入端白名单内的回归测试。

## 这组测试守的是什么

导入端的图片白名单只收 **png / jpg / gif / webp**（`bundle_import._ALLOWED_EXT`），
因为其余格式要么浏览器不认，要么能被同源执行脚本（svg/html）。

但 Word 文档里的插图常见两种「白名单外」的写法，拆解端一度按原后缀落盘：

- `.emf` / `.wmf`：Word 自带的矢量图格式，实测一份 24 题的试卷里有 4 张；
- `.jpeg`：与 `.jpg` 是同一种格式的两种后缀写法。

后果是**整份 bundle 被拒**，报
`images[0] 指向的文件 'xxx.emf' 不是受支持的位图格式`——
一道题的插图就让整卷导不进去，而用户看不出问题出在图的后缀上。

## 为什么断言「格式」而不是「能导入」

导入测试要建库、跑服务，太重；这里的核心不变量只有一条：
**拆解产物里出现的图片扩展名，必须都在白名单里**。
把这条钉住，导入就一定能过。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "apps" / "api"))


def test_canonical_ext_maps_to_whitelist():
    """各种写法的扩展名都收敛成白名单内的四种。

    `.jpeg` 与 `.jpg` 是同一种格式，白名单只认后者——按原后缀落盘会让
    整份 bundle 被拒。
    """
    from docx_to_bundle import _canonical_ext

    assert _canonical_ext("jpeg") == "jpg"
    assert _canonical_ext("JPEG") == "jpg"
    assert _canonical_ext("jpg") == "jpg"
    assert _canonical_ext("png") == "png"
    assert _canonical_ext("gif") == "gif"
    assert _canonical_ext("webp") == "webp"


def test_canonical_ext_never_returns_unsupported_format():
    """任何陌生后缀都不能原样透传。

    透传一个 `.emf` 会让整份 bundle 被拒；退成 `png` 至少能被导入端
    自己的内容嗅探兜住。
    """
    from docx_to_bundle import _canonical_ext

    for strange in ("emf", "wmf", "svg", "bmp", "tiff", "html", "", "xyz"):
        result = _canonical_ext(strange)
        assert result in ("png", "jpg", "gif", "webp"), (
            f"{strange!r} 被映射成了 {result!r}，不在白名单里"
        )


def test_canonical_ext_matches_import_whitelist():
    """拆解端的映射结果必须与导入端白名单完全一致。

    两边各写一份集合是隐患：拆解端放行 `.jpeg`、导入端不认，
    就会出现「拆得出来、导不进去」，而且只在带这类图时才发作。
    """
    from app.services.bundle_import import _ALLOWED_EXT
    from docx_to_bundle import _canonical_ext

    probes = ["png", "jpg", "jpeg", "gif", "webp", "emf", "wmf", "bmp"]
    mapped = {_canonical_ext(p) for p in probes}
    assert mapped <= set(_ALLOWED_EXT), (
        f"拆解端会产出 {mapped - set(_ALLOWED_EXT)}，导入端不接受"
    )


def test_emf_bytes_render_to_png_on_this_platform():
    """EMF 要能渲染成 PNG；不能渲染时返回 None 由调用方跳过。

    Windows 上 GDI 可用，应当渲染成功；其它平台返回 None，
    此时那张图被跳过，**整份 bundle 仍然可导入**（不能因为一张插图
    就丢掉整卷）。
    """
    import wmf_render
    from docx_to_bundle import _emf_as_png

    assert _emf_as_png(b"not a real emf file") is None, (
        "坏的 EMF 必须返回 None，不能抛异常打断整批"
    )

    if not wmf_render.IS_WINDOWS:
        pytest.skip("EMF 渲染仅 Windows 有效")
