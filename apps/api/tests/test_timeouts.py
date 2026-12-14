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


LIMIT = 100

REVSHEAF_LIMIT = 200


def test_revsheaf_default_timeout_is_200():
    """RevSheaf 调用上限单独是 200 秒，不是全局的 100。

    ## 为什么这一处必须比全局长

    RevSheaf 引擎自己的超时是 `TIMEOUT_FLOOR_SECONDS = 180` 秒起（按体积
    最多 900）。外层若比它短，就会**永远先超时**，于是内层那些真正有用的
    提示（「这份文档可能包含大量高分辨率图片……可以先压缩，或者拆成几个
    小文件再转」）一次也拿不到——用户只看到「超时」，不知道自己该做什么。

    200 比内层下限长 20 秒：一般文件内层先触发、给出可操作的原因；真正
    卡死时外层仍兜底，且会连整棵进程树一起收（`_run_in_group`）。

    孤儿问题已由进程组解决，所以这里拉长不再有「留一堆孤儿」的代价。
    """
    import revsheaf_prep

    assert revsheaf_prep.DEFAULT_TIMEOUT == REVSHEAF_LIMIT


def test_revsheaf_pdf_export_timeout_is_200():
    """转 PDF 同样用 200 秒，与其余命令一致。"""
    import revsheaf_prep

    assert revsheaf_prep.PDF_EXPORT_TIMEOUT == REVSHEAF_LIMIT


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

    **不含 `scripts/revsheaf_prep.py`**：那一处的上限刻意是 200 秒，理由见
    `test_revsheaf_default_timeout_is_200`。它是唯一按内层节奏放宽的地方。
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


def test_revsheaf_is_above_engine_floor():
    """RevSheaf 外层超时必须**长于**引擎内层下限，否则永远先超时。

    这是唯一需要「反向」约束的：其余地方都在往下压，只有这里必须比内层长，
    否则内层的可操作提示永远拿不到。

    内层下限读 RevSheaf 源码；没装则跳过（不能凭外部版本未装就假定它变了）。
    """
    import revsheaf_prep

    sheaf = revsheaf_prep.find()
    if sheaf is None:
        pytest.skip("本机没装 RevSheaf，无法核对内层下限")

    source = (sheaf.backend / "features" / "office_convert.py")
    if not source.is_file():
        pytest.skip("找不到 office_convert.py")

    text = source.read_text(encoding="utf-8")
    found = re.search(r"TIMEOUT_FLOOR_SECONDS\s*=\s*(\d+)", text)
    if not found:
        pytest.skip("RevSheaf 源码里没找到 TIMEOUT_FLOOR_SECONDS")

    floor = int(found.group(1))
    assert revsheaf_prep.DEFAULT_TIMEOUT > floor, (
        f"外层 {revsheaf_prep.DEFAULT_TIMEOUT} 秒不长于内层下限 {floor} 秒，"
        f"内层的错误提示永远拿不到")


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
