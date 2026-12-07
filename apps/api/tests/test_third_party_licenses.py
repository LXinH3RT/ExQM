"""第三方许可清单必须与实际依赖一致。

## 这组测试守的是什么

`THIRD-PARTY-LICENSES.md` 是给人看的，但它容易**悄悄过期**：
升级一个依赖、加一个新依赖，没人会记得回去改那份表。而过期的许可清单
比没有更糟——别人照着它判断「能商用」，实际却带着一个 AGPL 组件。

所以钉住三条：

1. 清单里列的组件，必须覆盖 `requirements-pack.txt` 里的全部依赖；
2. 清单里必须明确写出 PyMuPDF 是 AGPL（这是唯一有商用风险的一项）；
3. 清单文件必须真的进发布包、且在更新器白名单里，否则用户拿不到它。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "THIRD-PARTY-LICENSES.md"
REQUIREMENTS = ROOT / "scripts" / "requirements-pack.txt"


def pinned_names() -> set[str]:
    """从钉死清单里取出包名（去掉版本号、平台标记与注释）。"""
    names = set()
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = line.split(";")[0].strip()
        if not line or line.startswith("#"):
            continue
        name = re.split(r"[=<>!~\[]", line)[0].strip()
        if name:
            names.add(name.lower().replace("_", "-"))
    return names


def test_manifest_exists():
    assert MANIFEST.is_file(), "缺少 THIRD-PARTY-LICENSES.md"


def test_manifest_covers_every_pinned_dependency():
    """每个钉死的依赖都要在清单里出现。

    漏一个的后果是：用户看不到它的许可证，以为整包都是 MIT。
    """
    text = MANIFEST.read_text(encoding="utf-8").lower().replace("_", "-")
    missing = sorted(
        name for name in pinned_names()
        if name not in text
    )
    assert not missing, (
        f"这些依赖在 requirements-pack.txt 里但没写进许可清单：{missing}"
    )


def test_manifest_flags_agpl():
    """清单必须把 PyMuPDF 的 AGPL 明确写出来。

    这是唯一一项会让「MIT 项目」在商用上受限的依赖。它被写漏或写淡，
    读清单的人就会得出错误结论。
    """
    text = MANIFEST.read_text(encoding="utf-8")
    upper = text.upper()
    assert "AGPL" in upper, "清单里没有提到 AGPL"
    assert "PYMUPDF" in upper, "清单里没有提到 PyMuPDF"

    section = re.search(r"PyMuPDF.{0,400}", text, re.S | re.I)
    assert section, "找不到 PyMuPDF 那一段"
    assert "AGPL" in section.group(0).upper(), (
        "PyMuPDF 那一段没写 AGPL"
    )


def test_manifest_warns_commercial_use():
    """清单要说明商用前需要处理，而不是只列协议名。"""
    text = MANIFEST.read_text(encoding="utf-8")
    assert "商业" in text or "商用" in text, "没有提到商业用途"
    assert "授权" in text, "没有提到需要另行取得授权"


def test_manifest_ships_and_is_updatable():
    """清单文件要真的进发布包，且在更新器白名单里。

    只在仓库里有、包里没有，用户就看不到——离线阅读才是它最需要
    被看到的时候。

    这里刻意查**拷贝逻辑本身**而不只是白名单常量：打包脚本曾把根文件
    的拷贝写成硬编码的两个名字（`("README.md", "LICENSE")`），
    于是即便把新文件加进白名单，它也照样进不了包。实测踩过一次：
    白名单加了、自检也通过，解压一看文件根本不在。
    """
    build = (ROOT / "scripts" / "build_release.py").read_text(encoding="utf-8")
    assert "THIRD-PARTY-LICENSES.md" in build, (
        "build_release.py 里没有许可清单"
    )

    copy_section = re.search(
        r'for name in \(([^)]*)\):\s*\n\s*source = ROOT / name', build)
    assert copy_section, (
        "找不到根文件的拷贝循环；若改了写法，请同步更新本条测试"
    )
    copied = re.findall(r'"([^"]+)"', copy_section.group(1))
    assert "THIRD-PARTY-LICENSES.md" in copied, (
        f"拷贝循环只拷贝 {copied}，许可清单不会进包"
    )

    import app.services.updater as updater

    assert "THIRD-PARTY-LICENSES.md" in updater.UPDATABLE_FILES, (
        "更新器白名单里没有许可清单，在线更新会拒绝它"
    )


def test_readme_points_to_manifest():
    """README 要指向那份清单，否则大多数人不会知道它存在。"""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "THIRD-PARTY-LICENSES.md" in readme
    assert "MIT" in readme


def test_project_license_is_mit():
    license_file = ROOT / "LICENSE"
    assert license_file.is_file()
    text = license_file.read_text(encoding="utf-8")
    assert "MIT License" in text
