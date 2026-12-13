"""超时阈值：全局上限统一为 100 秒。

## 为什么要钉

超时值是「出问题多久才发现」的上限，散在十几个文件里。改一个不影响任何
测试通过与否，所以只能靠断言守。

## 为什么是 100 秒

实测数据：

- RevSheaf 转 PDF 正常 5–20 秒，曾遇到一次静默空转耗掉 185 秒；
- 大模型单次拆解调用通常 20–60 秒；
- 更新包下载 30 MB 在慢网络下约 60 秒。

100 秒覆盖正常情况并留出余量，同时把「卡住」的发现时间从 900 秒压到
100 秒。两次重试最坏 200 秒，比原来一次就等 900 秒合理得多。

## 哪些不算在内

启动探测类超时**故意保持短**（2–5 秒）：健康检查、进程退出等待、打包
自检的接口探测。它们等的是「有没有起来」，不是「活干完没有」，改成 100 秒
会让「服务起没起」判定卡死。这份清单也一起钉住，防止有人「统一」时
把它们也改掉。
"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

LIMIT = 100


def test_revsheaf_default_timeout_is_100():
    import revsheaf_prep

    assert revsheaf_prep.DEFAULT_TIMEOUT == LIMIT


def test_revsheaf_pdf_export_timeout_is_100():
    import revsheaf_prep

    assert revsheaf_prep.PDF_EXPORT_TIMEOUT == LIMIT


def test_export_pdf_passes_the_limit_explicitly():
    """`_export_pdf` 要显式传超时，不能只靠默认值。

    它以前不传，吃的是 900 秒的默认值——一次空转就把整条拆解流程拖住
    三分钟以上。显式传值之后，这两处将来各自调整也不会互相牵连。
    """
    text = (ROOT / "scripts" / "revsheaf_prep.py").read_text(encoding="utf-8")
    body = text.split("def _export_pdf", 1)[1].split("\ndef ", 1)[0]
    assert "timeout=PDF_EXPORT_TIMEOUT" in body, (
        "_export_pdf 没有显式传 PDF_EXPORT_TIMEOUT")


def test_updater_download_timeout_is_100():
    import app.services.updater as updater

    assert updater.DOWNLOAD_TIMEOUT == LIMIT


def test_updater_metadata_timeout_stays_short():
    """查清单是轻量请求，30 秒足够，不必拉到 100 秒。

    这条是「不要一刀切」的守卫：清单 JSON 几百 KB，30 秒没回来就是网络
    有问题，等更久只是让用户多等。
    """
    import app.services.updater as updater

    assert updater.TIMEOUT == 30
    assert updater.TIMEOUT < LIMIT


def test_llm_timeout_is_100():
    import app.services.ingest_llm as ingest_llm

    assert ingest_llm.LLM_TIMEOUT == LIMIT


def test_katex_ready_timeout_is_100_seconds():
    """渲染等待用毫秒，别把 100 秒写成 100 毫秒。"""
    import app.services.pdf_render as pdf_render

    assert pdf_render.KATEX_READY_TIMEOUT_MS == LIMIT * 1000


@pytest.mark.parametrize("relative", [
    "scripts/build_release.py",
    "scripts/fetch_deps.py",
    "scripts/verify_package.py",
    "apps/api/tests/test_math_contract.py",
    "apps/api/app/services/updater.py",
    "apps/api/app/services/ingest_llm.py",
])
def test_no_long_timeouts_left(relative):
    """这些文件里不应再有超过 100 秒的等待值。

    只查 `timeout=` 与 `_TIMEOUT` 这类字面量，不解析变量引用——变量已经
    由上面几条用例单独钉住了。
    """
    text = (ROOT / relative).read_text(encoding="utf-8")
    over = []
    for match in re.finditer(r"timeout\s*=\s*(\d{3,})", text):
        value = int(match.group(1))
        if value > LIMIT:
            line = text[:match.start()].count("\n") + 1
            over.append(f"第 {line} 行 timeout={value}")
    assert not over, (
        f"{relative} 里还有超过 {LIMIT} 秒的等待：{over}")


def test_startup_probes_stay_short():
    """启动探测类超时必须保持短——它们等的是「起没起」，不是「干完没」。

    `launcher.py` 的健康检查若等到 100 秒，服务起不来时用户会干等一分半
    才看到错误。
    """
    text = (ROOT / "launcher.py").read_text(encoding="utf-8")
    values = [int(m.group(1))
              for m in re.finditer(r"timeout=(\d+)", text)]
    assert values, "launcher.py 里没找到任何超时"
    assert max(values) <= 15, (
        f"launcher.py 里有 {max(values)} 秒的等待，启动探测不该这么长")
