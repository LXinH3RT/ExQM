"""RevSheaf 前处理的调用契约。

## 这组测试对应的问题

`revsheaf_prep.py` 调 RevSheaf 后端的三条命令。参数名写错时不会在导入期
报错，只在**真跑的时候**炸，而且报的是后端的 `TypeError`：

    formula_convert 失败：TypeError: run() got an unexpected keyword argument 'source'

实测遇到的就是这条：RevSheaf 1.10.2 的 `formula_convert.run(inputs, target,
output_directory=None)` 已经没有 `source` 参数（来源由后端自动检测）。

## 两个必须钉住的契约

1. **参数名与后端签名一致**。这是外部接口，改了对方就报 TypeError。
   判据用「传进去的键必须都在后端接受的形参里」，读的是本地安装的
   RevSheaf 源码；没装则跳过。
2. **绝不能就地改写用户的原件**。`formula_convert` 是就地写回，且
   `target="omml"` 分支**不创建任何备份**。所以调用方必须先复制工作副本。

第 2 条不依赖 RevSheaf 是否安装，用桩对象就能测——它是我们自己的责任，
不能因为对方改了行为就放过。
"""
import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

import revsheaf_prep  # noqa: E402


def _backend_run_params(feature_dir: Path, command: str) -> set[str]:
    """从 RevSheaf 后端源码里读出某个命令的 `run()` 形参名。"""
    module = feature_dir / f"{command}.py"
    if not module.is_file():
        return set()
    tree = ast.parse(module.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "run":
            args = node.args
            names = {a.arg for a in args.args}
            names |= {a.arg for a in args.posonlyargs}
            names |= {a.arg for a in args.kwonlyargs}
            return names
    return set()


def _revsheaf_feature_dir() -> Path | None:
    sheaf = revsheaf_prep.find()
    if sheaf is None:
        return None
    candidate = sheaf.backend / "features"
    return candidate if candidate.is_dir() else None


PAYLOADS = {
    "formula_convert": {"inputs": ["a.docx"], "target": "omml"},
    "document_convert": {"inputs": ["a.doc"], "target_format": "docx",
                         "output_directory": "."},
    "pdf_export": {"inputs": ["a.docx"], "output_directory": "."},
}


@pytest.mark.parametrize("command", sorted(PAYLOADS))
def test_payload_keys_match_backend_signature(command):
    """传给后端的键必须都是它 `run()` 接受的形参。

    `_cwd` 之类私有键会被 `call()` 过滤掉，不会传过去，所以要排除。
    """
    feature_dir = _revsheaf_feature_dir()
    if feature_dir is None:
        pytest.skip("本机没装 RevSheaf，无法核对后端签名")

    accepted = _backend_run_params(feature_dir, command)
    assert accepted, f"没能从 {command}.py 读出 run() 形参"

    sent = {k for k in PAYLOADS[command] if not k.startswith("_")}
    extra = sorted(sent - accepted)
    assert not extra, (
        f"{command} 传了后端不接受的参数 {extra}；"
        f"后端接受：{sorted(accepted)}")


def test_formula_convert_does_not_send_source():
    """`source` 必须不再出现。

    RevSheaf 1.10.2 起来源由后端 `detected_source()` 自动判断。我们这边
    仍然传 `source` 时，后端抛 `TypeError: run() got an unexpected keyword
    argument 'source'`，整条公式转换失败。

    **参数是放在字典里的第二个位置实参**，不是关键字实参，所以要在
    `ast.Dict` 的键里找——只查 `node.keywords` 会漏（第一版就是这么写的，
    故意加回 `source` 都测不出来）。
    """
    text = Path(revsheaf_prep.__file__).read_text(encoding="utf-8")
    tree = ast.parse(text)
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name != "call":
            continue
        if len(node.args) < 2:
            continue
        first, second = node.args[0], node.args[1]
        if not (isinstance(first, ast.Constant)
                and first.value == "formula_convert"):
            continue
        if not isinstance(second, ast.Dict):
            continue
        for key in second.keys:
            if isinstance(key, ast.Constant) and key.value == "source":
                offenders.append(node.lineno)
    assert not offenders, (
        f"formula_convert 调用仍在传 source（行 {offenders}）；"
        f"RevSheaf 1.10.2 不接受这个参数")


def test_prepare_copies_before_converting(tmp_path, monkeypatch):
    """`prepare()` 必须复制工作副本再交给 RevSheaf。

    `formula_convert` 就地写回且不打备份（`target="omml"` 分支），
    直接把用户原件交过去就改掉了——用户的素材可能只有这一份。

    用桩对象验证：记录「交给后端的那条路径」是否等于用户原件。
    """
    source = tmp_path / "用户原件.docx"
    source.write_bytes(b"PK\x03\x04fake docx content")
    workdir = tmp_path / "work"
    workdir.mkdir()

    seen: list[str] = []
    copied: list[str] = []

    class FakeSheaf:
        home = tmp_path
        python = tmp_path / "py"
        backend = tmp_path
        engine = tmp_path

        def call(self, command, payload, timeout=revsheaf_prep.DEFAULT_TIMEOUT):
            seen.append(command)
            raw_inputs = payload.get("inputs") or []
            if command == "formula_convert":
                for item in raw_inputs:
                    assert Path(item) != source.resolve(), (
                        "formula_convert 拿到用户原件路径，原件会被就地改写")
                    copied.append(item)

            if command == "formula_convert":
                given = payload["inputs"][0]
                produced = workdir / "converted.docx"
                produced.write_bytes(b"PK\x03\x04converted")
                outs = [{"input": given, "output": str(produced),
                         "status": "converted", "converted": 3, "total": 3}]
                return {"done": 1, "results": outs, "failures": []}
            if command == "pdf_export":
                out = workdir / "pdf" / "out.pdf"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"%PDF-1.4")
                return {"done": 1, "results": [
                    {"input": payload["inputs"][0], "output": str(out)}],
                    "failures": []}
            return {"done": 0, "results": [], "failures": []}

    result = revsheaf_prep.prepare(source, workdir, sheaf=FakeSheaf())

    assert "formula_convert" in seen, "没有调用 formula_convert"
    assert source.read_bytes() == b"PK\x03\x04fake docx content", (
        "原件被改动了")
    assert copied, "没有任何工作副本被创建，formula_convert 会就地改写原件"


def test_working_copy_never_overwrites(tmp_path):
    """反复处理同一份文件时，工作副本按编号递增，不互相覆盖。"""
    source = tmp_path / "同名.docx"
    source.write_bytes(b"v1")
    workdir = tmp_path / "w"
    workdir.mkdir()

    first = revsheaf_prep._working_copy(source, workdir)
    second = revsheaf_prep._working_copy(source, workdir)
    assert first != second, "两次调用拿到同一个路径，会互相覆盖"
    assert first.is_file() and second.is_file()
    assert first.read_bytes() == second.read_bytes() == b"v1"


def test_export_pdf_retries_when_no_output(tmp_path):
    """`pdf_export` 无产出时要重试一次。

    实测同一份文件第一次跑返回 done=0/failed=0/skipped=0、PDF 目录为空
    （耗时约 185 秒，LibreOffice 侧无任何错误）；紧接着再跑就正常。
    不重试等于白等一次长跑。

    真正的失败（抛 RevSheafError）不重试——重试只会把错误重复一遍。
    """
    docx = tmp_path / "a.docx"
    docx.write_bytes(b"x")
    workdir = tmp_path / "work"

    calls: list[int] = []

    class FakeSheaf:
        def call(self, command, payload, timeout=revsheaf_prep.DEFAULT_TIMEOUT):
            calls.append(1)
            if len(calls) == 1:
                return {"done": 0, "results": [], "failures": []}
            out = workdir / "pdf" / "a.pdf"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"%PDF-1.4")
            return {"done": 1, "results": [
                {"input": str(docx), "output": str(out), "size": 8}],
                "failures": []}

    notes: list[str] = []
    produced = revsheaf_prep._export_pdf(FakeSheaf(), docx, workdir, notes.append)

    assert len(calls) == 2, f"只调了 {len(calls)} 次，没有重试"
    assert produced is not None and produced.is_file()
    assert any("重试" in n for n in notes)


def test_export_pdf_gives_up_after_two_empty_runs(tmp_path):
    """两次都没产出就放弃，不能无限重试。"""
    docx = tmp_path / "a.docx"
    docx.write_bytes(b"x")
    workdir = tmp_path / "work"

    calls: list[int] = []

    class FakeSheaf:
        def call(self, command, payload, timeout=revsheaf_prep.DEFAULT_TIMEOUT):
            calls.append(1)
            return {"done": 0, "results": [], "failures": []}

    notes: list[str] = []
    produced = revsheaf_prep._export_pdf(FakeSheaf(), docx, workdir, notes.append)

    assert len(calls) == 2
    assert produced is None
    assert any("两次" in n for n in notes)
