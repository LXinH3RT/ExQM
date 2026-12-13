"""RevSheaf 前处理（可选增益步骤）的回归测试。

## 这组测试守的是什么

拆解流程里加了一层「装了 RevSheaf 就先做前处理」的逻辑。它必须是**纯增益**：

1. **没装时零影响。** 用户机器上没有 RevSheaf 是常态，那条路径不能有任何改变，
   也不能因为探测本身出错而让拆解失败；
2. **装了但转换失败时能退回去。** 引擎缺失、超时、产物损坏，都要退回原流程
   继续拆，而不是抛异常；
3. **坏公式不能进库。** 实测 RevSheaf 的 OLE→OMML 在带向量箭头的公式上
   会产出损坏结构（`\\rightarrow` 截成字面 `rrow`、`\\overset` 变空）。
   这类产物比本项目自己的 MTEF 路径还差，必须检测出来并放弃它。

## 为什么不真的调用 RevSheaf

测试机器上不一定装了它，而 CI 上肯定没有。所以这里只测**决策逻辑**：
探测、开关、损坏判据、回退路径，都用可控的假安装与假产物验证。
真实调用另由手工命令 `python scripts/revsheaf_prep.py <文件>` 覆盖。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import revsheaf_prep  # noqa: E402


@pytest.fixture
def fake_install(tmp_path, monkeypatch):
    """造一份结构完整但内容是假的 RevSheaf 安装。

    `build()` 可重复调用：它先把目标目录清空再建，避免第二次调用时
    因为目录已存在而报 `FileExistsError`（这正是第一版的问题）。
    """

    def build(name: str = "revsheaf") -> Path:
        home = tmp_path / name
        if home.exists():
            import shutil

            shutil.rmtree(home)
        (home / "runtime" / "backend").mkdir(parents=True)
        (home / "runtime" / "backend" / "main.py").write_text(
            "", encoding="utf-8")
        python = home / "runtime" / "python.exe"
        python.write_text("", encoding="utf-8")
        (home / "engine" / "bin").mkdir(parents=True)
        (home / "engine" / "bin" / "dsoffice.exe").write_text(
            "", encoding="utf-8")
        return home

    build()
    monkeypatch.setenv("REVSHEAF_HOME", str(tmp_path / "revsheaf"))
    return build


def test_missing_install_returns_none(monkeypatch, tmp_path):
    """没装就返回 None，不抛异常。

    这是绝大多数用户的路径：探测必须安静地报告「没有」。
    """
    monkeypatch.setenv("REVSHEAF_HOME", str(tmp_path / "nowhere"))
    assert revsheaf_prep.find() is None
    assert revsheaf_prep.is_available() is False


def test_override_env_is_authoritative(tmp_path, monkeypatch):
    """设了 `REVSHEAF_HOME` 就只认它，不再扫其他位置。

    否则用户想临时关掉前处理时把它指向空目录，却仍被别处的安装命中，
    会以为这个开关不起作用（实测踩过）。
    """
    monkeypatch.setenv("REVSHEAF_HOME", str(tmp_path / "empty"))
    assert revsheaf_prep.find() is None


def test_incomplete_install_is_not_accepted(fake_install, tmp_path, monkeypatch):
    """目录存在但缺解释器或缺引擎时，不算可用。

    只看到目录就认为可用，会让后续调用以难以理解的方式失败。
    """
    home = fake_install()
    assert revsheaf_prep.find() is not None

    (home / "engine" / "bin" / "dsoffice.exe").unlink()
    monkeypatch.setenv("REVSHEAF_HOME", str(home))
    assert revsheaf_prep.find() is None, "缺引擎时不该被判定为可用"


def test_no_install_means_no_preprocessing(monkeypatch, tmp_path):
    """没有 RevSheaf 时 `may_prepare` 原样返回，且不留临时目录。"""
    monkeypatch.setenv("REVSHEAF_HOME", str(tmp_path / "nowhere"))
    source = tmp_path / "卷子.docx"
    source.write_text("x", encoding="utf-8")

    prepared = revsheaf_prep.may_prepare(source)
    assert prepared.document == source
    assert prepared.pdf is None
    assert prepared.workdir is None


def test_broken_omml_is_counted(tmp_path):
    """损坏的公式要被数出来，好的不算。

    判据取自两条真实损坏样本，都在带向量箭头时出现。
    """
    def make(body: str, name: str = "x.docx") -> Path:
        import zipfile

        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(
                "word/document.xml",
                '<w:document xmlns:w="w" xmlns:m="m"><w:body>'
                + body + "</w:body></w:document>",
            )
        return path

    good = make(
        '<m:oMath><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num>'
        '<m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath>',
        "good.docx",
    )
    assert revsheaf_prep._damaged_count(good) == 0

    broken = make(
        '<m:oMath><m:acc><m:accPr/><m:e/></m:acc>'
        '<m:r><m:t>rrow</m:t></m:r></m:oMath>',
        "broken.docx",
    )
    assert revsheaf_prep._damaged_count(broken) == 1, "字面 rrow 是转换损坏的特征"


def test_damaged_formula_is_replaced_not_whole_file_dropped(tmp_path):
    """坏的公式换成占位文字，好的公式原样保留。

    这是本模块最重要的一条行为约定：一份卷子坏 2 条公式时，
    **不能整份放弃转换**——那会把另外 162 条的好处一起丢掉。
    用户要的是「别给我错公式」，不是「别做转换」。
    """
    import re
    import zipfile

    path = tmp_path / "混合.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="w" xmlns:m="m"><w:body>'
            '<w:p>'
            '<m:oMath><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num>'
            '<m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath>'
            '<m:oMath><m:acc><m:accPr/><m:e/></m:acc>'
            '<m:r><m:t>rrow</m:t></m:r></m:oMath>'
            '<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>'
            '</w:p></w:body></w:document>',
        )

    fixed = revsheaf_prep._neutralize_damaged(path)
    assert fixed is not None, "坏公式可以被就地替换，不该返回 None"
    assert fixed != path

    xml = zipfile.ZipFile(fixed).read(
        "word/document.xml").decode("utf-8", "replace")
    assert xml.count("〔公式待补〕") == 1, "只有损坏的那一条被替换"
    assert len(re.findall(r"<m:oMath\b", xml)) == 2, (
        "两条正常公式必须保留"
    )
    assert "rrow" not in xml, "损坏内容不能留在文件里"


def test_repair_keeps_package_intact(tmp_path):
    """修复后的 docx 仍是合法 zip，条目一个不少。

    这里不整包重写 XML，只换掉损坏的那一块——往返序列化会把
    `mc:Ignorable` 之类的扩展前缀改掉，Word 可能报「文件已损坏」。
    """
    import zipfile

    path = tmp_path / "in.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml",
                         '<w:document xmlns:w="w" xmlns:m="m"><w:body>'
                         '<m:oMath><m:r><m:t>rrow</m:t></m:r></m:oMath>'
                         "</w:body></w:document>")
        archive.writestr("word/styles.xml", "<styles/>")
        archive.writestr("[Content_Types].xml", "<Types/>")

    fixed = revsheaf_prep._neutralize_damaged(path)
    with zipfile.ZipFile(fixed) as archive:
        assert archive.testzip() is None
        assert sorted(archive.namelist()) == [
            "[Content_Types].xml", "word/document.xml", "word/styles.xml"
        ]


def test_breakage_patterns_match_real_samples():
    """三条判据要能认出实测的两条损坏，且不误伤正常公式。

    这两条原文来自真实试卷（见 AgentsReadMe 第 22 轮），
    在此作为固定样本，防止判据被后人放宽。
    """
    broken_samples = [
        r"\left|\frac{\overset{}{}}{}\right.rrow\}BC\}\overset{\to }{AC}",
        r"\left|\overset{}{}\right.rrow\}DE",
    ]
    for text in broken_samples:
        hits = [p.search(text) for p in revsheaf_prep._BREAKAGE]
        assert any(hits), f"没认出来：{text}"

    healthy = [
        r"|\frac{BC}{AC}|",
        r"y=2sin(\omega x+\phi)",
        r"\frac{\sqrt{15}}{3}",
        r"\left|a\right|=2sin15^{\circ}",
    ]
    for text in healthy:
        assert not any(p.search(text) for p in revsheaf_prep._BREAKAGE), (
            f"正常公式被误判：{text}"
        )


def test_failed_conversion_falls_back(monkeypatch, tmp_path, fake_install):
    """转换失败要退回原文件，不能抛异常。

    前处理是增益步骤：引擎挂了也该照常拆题，只是拿不到那层增益。
    """
    source = tmp_path / "卷子.docx"
    source.write_text("x", encoding="utf-8")

    class Boom(revsheaf_prep.RevSheaf):
        def call(self, command, payload, timeout=0):
            raise revsheaf_prep.RevSheafError("模拟引擎崩溃")

    monkeypatch.setattr(revsheaf_prep, "find", lambda: Boom(
        tmp_path, tmp_path / "py", tmp_path / "backend", tmp_path / "engine"))

    prepared = revsheaf_prep.may_prepare(source)
    assert prepared.document == source, "转换失败时必须用原文件继续"
    assert prepared.pdf is None
    assert prepared.workdir is None, "失败时要清掉临时目录"


def test_scratch_dir_stays_next_to_source(tmp_path):
    """临时目录要建在源文件旁边，不落到当前工作目录。

    本机 `%TEMP%` 不可写时 `tempfile.mkdtemp()` 会静默回退到 cwd，
    把中间产物撒进项目根目录（实测撒出过空目录）。
    """
    source = tmp_path / "素材" / "卷子.docx"
    source.parent.mkdir(parents=True)
    source.write_text("x", encoding="utf-8")

    workdir = revsheaf_prep.scratch_dir(source)
    assert workdir.parent == source.parent
    assert workdir.name.startswith(".revsheaf-")


def test_cleanup_removes_lock_files(tmp_path):
    """清理时连 LibreOffice 的锁文件一起删掉。

    `.~lock.xxx#` 不属于产物，留在用户目录里会让「按后缀挑文件」挑错。
    """
    workdir = tmp_path / "work"
    (workdir / "pdf").mkdir(parents=True)
    (workdir / "pdf" / "卷子.pdf").write_text("pdf", encoding="utf-8")
    (workdir / "pdf" / ".~lock.卷子.pdf#").write_text("lock", encoding="utf-8")
    (workdir / "卷子.docx").write_text("docx", encoding="utf-8")

    revsheaf_prep.cleanup(workdir)
    assert not workdir.exists()



def test_left_right_braces_are_not_damage():
    r"""合法的 \left\{...\right\} 不能被判成损坏。

    这条对应一个真实的误判：旧判据里有裸 \\} 正则，而 \right\} 的
    收尾本身就含 \}，于是合法公式被标成「〔公式待补〕」。
    用户照原卷去补一个本来就正确的公式，等于白做。

    Word 的定界符对象（m:d，括号字符为花括号）会被转换器输出成
    \left\{\right}x\right\} 这种形态，所以这不是假想的输入。
    """
    healthy = [
        r"U=\left\{1,2,3,4\right\}",
        r"\left\{\right}x\right\}",
        r"\left\{1,2\right\}\cup\left\{3\right\}",
        r"\{x|x^{2}-x-2\le 0\}",
        r"\left|a\right|",
        r"\frac{\sqrt{15}}{3}",
    ]
    for latex in healthy:
        assert not revsheaf_prep._is_damaged(latex), f"误判为损坏：{latex}"


def test_unbalanced_braces_are_still_damage():
    r"""真损坏仍要抓住：该配的没配上。

    放松判据时最容易犯的错是「一并放行」——把合法的放过去的同时，
    也把真正的损坏放过去了。这几条是必须仍然判坏的。

    **`\left\{\frac{1}{2}\right.` 不在这份清单里**：它是合法的
    （`\left` 开一个定界符，`\frac{1}{2}` 分组完整，`\right.` 表示右侧
    不显示）。早期的判据要求 `\left\{` 与 `\right\}` 数量相等，把它误判
    成损坏；实测一份 1088 条公式的试卷里，这种合法写法有 7 条，
    全被标成了 `〔公式待补〕`。
    """
    broken = [
        r"U=1,2,3,\}",
        r"\}",
        r"\{",
        r"\left\{a\right\}+\{b",
        r"\frac{1}{2",
    ]
    for latex in broken:
        assert revsheaf_prep._is_damaged(latex), f"漏判为正常：{latex}"


def test_left_right_with_unbalanced_visual_braces_is_healthy():
    r"""`\left\{` 与 `\right.` 不对称是合法的。

    Word 的定界符对象（`m:d`）会被转换器输出成这种形态——左花括号开、
    右侧用 `.` 表示不显示。方程组（`\therefore \left\{\begin{matrix}...
    \end{matrix}\right.`）几乎都是这个形状。

    这里钉住的是「不能因为 `\left\{` 比 `\right\}` 多就判损坏」。
    """
    healthy = [
        r"\left\{\frac{1}{2}\right.",
        r"\therefore \left\{\begin{matrix}a \\ b\end{matrix}\right.",
        r"\left\{\right}x\right\}",
        r"\left(\frac{1}{2}\right)",
    ]
    for latex in healthy:
        assert not revsheaf_prep._is_damaged(latex), f"误判为损坏：{latex}"


def test_known_corruption_sample_is_still_damage():
    r"""已知的真实损坏样本必须仍被判坏。

    
row 与空 \overset 这两条判据不能动——它们是带向量箭头公式
    转换损坏的特征，实测 164 条里命中 2 条、零误报。
    """
    sample = r"\left|\frac{^{}}{}\right.rrow\}BC\}{AC}^{\to}"
    assert revsheaf_prep._is_damaged(sample)
