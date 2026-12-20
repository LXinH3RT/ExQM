"""第三方许可清单必须与实际依赖一致。

## 这组测试守的是什么

`THIRD-PARTY-LICENSES.md` 是给人看的，但它容易**悄悄过期**：升级一个依赖、
加一个新依赖，没人会记得回去改那份表。而过期的许可清单比没有更糟——别人
照着它判断「能商用」，实际却带着一个 AGPL 组件。

1.2.0 起 PyMuPDF（AGPL-3.0）已换成 pylopdf（MIT），所以判据也变了：

1. 清单里列的组件，必须覆盖 `requirements-pack.txt` 里的全部依赖；
2. **反向也守**：清单里不能出现已不在依赖里的组件（防止清单写着
   PyMuPDF，而包里其实没有——那会让人误以为仍有 AGPL 义务）；
3. 清单必须写出「不含强著佐权组件」这个结论，这是替换的目的；
4. 清单文件必须真的进发布包、且在更新器白名单里，否则用户拿不到它。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "THIRD-PARTY-LICENSES.md"
REQUIREMENTS = ROOT / "scripts" / "requirements-pack.txt"

REMOVED_DEPENDENCIES = {"pymupdf", "fitz"}

_STRONG_COPYLEFT = ("AGPL", "GPL-3", "GPL-2", "SSPL")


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

    漏一个的后果是：用户看不到它的许可证，以为整包都跟着自有代码的协议走。
    """
    text = MANIFEST.read_text(encoding="utf-8").lower().replace("_", "-")
    missing = sorted(
        name for name in pinned_names()
        if name not in text
    )
    assert not missing, (
        f"这些依赖在 requirements-pack.txt 里但没写进许可清单：{missing}"
    )


def test_requirements_no_longer_pin_agpl_dependency():
    """`requirements-pack.txt` 里不能再有 PyMuPDF。

    这条是替换的**目的**本身。PyMuPDF 是 AGPL-3.0，是发布包里唯一一项会
    限制商用的组件；它一旦被加回去，整个包重新带上源码公开义务。
    """
    pinned = pinned_names()
    leaked = pinned & REMOVED_DEPENDENCIES
    assert not leaked, (
        f"发布依赖里又出现了 {sorted(leaked)}；PyMuPDF 是 AGPL-3.0，"
        f"重新引入会让整个发布包受源码公开义务约束。"
        f"若确有必要，请先确认已取得商业授权，并在清单里写清。"
    )
    assert "pylopdf" in pinned, "PDF 引擎依赖缺失，拆解与出图都会失败"


def test_manifest_states_there_is_no_copyleft():
    """清单必须明确写出「不含强著佐权组件」这个结论。

    替换的全部价值就在于这句话。清单若不写，读的人无法判断包能不能商用
    ——那正是这次改动之前的状态。
    """
    text = MANIFEST.read_text(encoding="utf-8")
    assert "强著佐权" in text or "copyleft" in text.lower(), (
        "清单没有写明是否含强著佐权组件，读者无法判断能否商用")
    head = text[:4000]
    assert "不含" in head, "清单开头没有给出「不含强著佐权组件」的结论"


def test_manifest_does_not_still_list_pymupdf_as_a_dependency():
    """清单不能再把 PyMuPDF 当成依赖列出来。

    历史说明可以写（它解释为什么换引擎），但不能出现在依赖表里：
    一份「含 PyMuPDF」的清单会让读者以为仍有 AGPL 义务，
    与事实相反同样是错的。
    """
    text = MANIFEST.read_text(encoding="utf-8")
    for row in text.splitlines():
        if not row.startswith("|"):
            continue
        if "| pylopdf" in row or "pylopdf |" in row:
            continue
        assert "pymupdf" not in row.lower(), (
            f"许可清单的表格里还列着 PyMuPDF：{row.strip()}")
        assert "fitz" not in row.lower(), (
            f"许可清单的表格里还列着 fitz：{row.strip()}")


def test_manifest_keeps_the_history_of_the_swap():
    """替换的来历要留档。

    只写「现在是 MIT」而不写「以前是什么、为什么要换」，下一位读者会
    看不懂这份清单的结论从哪来——「不含强著佐权组件」这句话是相对什么而言的。
    """
    text = MANIFEST.read_text(encoding="utf-8")
    assert "AGPL" in text.upper(), "清单里没有提到 AGPL，替换的动机就丢失了"
    assert "PyMuPDF" in text, "清单里没有提到被替换掉的 PyMuPDF"


def test_manifest_does_not_promise_a_switch_back():
    """清单不能再写「可切回 PyMuPDF」。

    代码里已经删掉了双后端与 `EXQM_PDF_ENGINE` 开关。清单若还写着
    「临时切回即可」，用户会照它去设一个不存在的开关，以为已经绕过了
    AGPL——这比不写更糟。
    """
    text = MANIFEST.read_text(encoding="utf-8")
    for gone in ("EXQM_PDF_ENGINE", "可选第二后端", "临时切回"):
        assert gone not in text, (
            f"许可清单里还写着「{gone}」，但代码里已经没有这个开关了；"
            f"照它操作的用户会以为问题被绕过")


def test_manifest_documents_the_new_engine_tradeoffs():
    """换引擎的代价必须写在清单里，不能只写「已换成 MIT」。

    出图体积更大、上游标为 Inactive 且**没有回退引擎**——这几条是选 pylopdf
    的已知代价，不写就等于隐瞒。
    """
    text = MANIFEST.read_text(encoding="utf-8")
    assert "Inactive" in text or "成熟度" in text, (
        "清单没有提 pylopdf 的成熟度风险")
    assert "1.5" in text or "体积" in text, (
        "清单没有提 pylopdf 出图体积更大")


def test_manifest_warns_commercial_use():
    """清单要说明旧版本仍受限，而不是只说「现在自由了」。"""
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

    assert "THIRD-PARTY-LICENSES.md" not in updater.FORBIDDEN_ROOTS, (
        "许可清单被列进更新禁区了，在线更新会拒绝它"
    )


def test_readme_points_to_manifest():
    """README 要指向那份清单，否则大多数人不会知道它存在。"""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "THIRD-PARTY-LICENSES.md" in readme
    assert "MITNC-1.0" in readme


def test_project_license_is_mitnc():
    """自有代码的许可证是 MITNC-1.0（MIT + NO CLAUDE）。

    它沿用 MIT 的全部宽松条款，但把 Anthropic, PBC 及其关联方/产品排除在
    授权之外，并保留文本与数据挖掘的选择退出。属于 source-available，
    不是 OSI 认证的开源许可证——这一点必须写清楚，不能还标成 MIT。
    """
    license_file = ROOT / "LICENSE"
    assert license_file.is_file()
    text = license_file.read_text(encoding="utf-8")

    assert "MIT + NO CLAUDE License (MITNC-1.0)" in text
    assert "SPDX-License-Identifier: LicenseRef-MITNC-1.0" in text
    assert "NO CLAUDE EXCLUSION" in text
    assert "Anthropic, PBC" in text
    assert "Copyright (c) 2026 LXinH3RT" in text
    assert "The Shop" not in text, "版权行还是上游模板的名字，没替换成项目作者"
