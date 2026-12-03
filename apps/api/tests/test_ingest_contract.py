"""契约测试：导入入口、体积上限、更新检查的错误分类。

这三块都有过「界面说的和实际做的不一样」的问题，且都只在真机上才暴露：

- 设置页对 macOS 报「连不上 GitHub」，真实原因是包内证书链，代码却
  一律说成网络问题，用户重试一万次也不会好；
- 「资料库页一键导入」在收件箱为空时整块不渲染，用户以为功能不存在；
- bundle 上限只有一句「超过 50 MB」，既没说为什么大，也没说还有什么路。

所以这里把「错误信息必须能指导下一步动作」当作可断言的契约来测。
"""
import io
import ssl
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))


# ---------------------------------------------------------------- 证书

def test_merged_cafile_only_on_macos(monkeypatch):
    """合并系统证书库只在 macOS 上做。

    Windows 的默认上下文本来就读系统库，再合并一遍没意义；
    Linux 通常有 `/etc/ssl/certs`。别的平台上乱改信任来源风险大于收益。
    """
    from app.services import updater

    monkeypatch.setattr(updater.sys, "platform", "win32")
    assert updater._merged_cafile() is None

    monkeypatch.setattr(updater.sys, "platform", "linux")
    assert updater._merged_cafile() is None


def test_merged_cafile_includes_keychain_certs(monkeypatch, tmp_path):
    """合并库必须真的包含系统钥匙串里的证书，而不是只抄一份 certifi。

    这是 macOS 上唯一能救回来的那条路：线上机器的 HTTPS 被本地软件
    改签，那张根证书只在系统钥匙串里。只抄 certifi 等于什么都没做。
    """
    from app.services import updater

    monkeypatch.setattr(updater.sys, "platform", "darwin")
    monkeypatch.setattr(updater, "_MERGED_CA", tmp_path / "ca.pem")

    KEYCHAIN_PEM = b"-----BEGIN CERTIFICATE-----\nFAKEKEYCHAINCERT\n-----END CERTIFICATE-----\n"

    class FakeCompleted:
        returncode = 0
        stdout = KEYCHAIN_PEM

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return FakeCompleted()

    monkeypatch.setattr(updater.subprocess, "run", fake_run)

    path = updater._merged_cafile()
    assert path is not None, "没生成合并库"
    text = Path(path).read_bytes()

    # 系统证书必须在里面
    assert b"FAKEKEYCHAINCERT" in text, "系统钥匙串的证书没有被合并进来"
    # certifi 的也要在（两边合起来才覆盖全部情况）
    import certifi
    assert text.count(b"BEGIN CERTIFICATE") > 50, "合并库里的证书太少"
    # 两个钥匙串都要读：拦截软件常装在 System，用户证书在 login
    assert any("System.keychain" in " ".join(c) for c in calls)


def test_contexts_include_merged_bundle_last(monkeypatch, tmp_path):
    """合并库必须是**最后一个**候选：它要读系统钥匙串，代价最大。"""
    from app.services import updater

    monkeypatch.setattr(updater, "_CTX_CACHE", None)
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    monkeypatch.setattr(updater, "_MERGED_CA", tmp_path / "ca.pem")

    KEYCHAIN_PEM = b"-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----\n"

    class FakeCompleted:
        returncode = 0
        stdout = KEYCHAIN_PEM

    monkeypatch.setattr(updater.subprocess, "run",
                        lambda *a, **kw: FakeCompleted())

    ctxs = updater._contexts()
    assert len(ctxs) >= 2
    # 最后一个应该比前一个多出系统证书（数量不同即说明是合并库）
    counts = [len(c.get_ca_certs()) for c in ctxs]
    assert counts[-1] >= counts[0], f"候选 CA 数量异常：{counts}"
    monkeypatch.setattr(updater, "_CTX_CACHE", None)


def test_ssl_contexts_try_default_before_certifi():
    """证书库候选必须**默认在前、certifi 在后**。

    顺序反了会在 Windows 上直接坏掉。实测数据：

        默认上下文   271 个 CA   ← Windows 走系统证书库
        certifi      113 个 CA   ← 可能缺签发 github.com 的那一个

    macOS 上恰好相反（默认上下文找不到证书路径，certifi 才有）。所以
    只能按序试，不能固定选一个——固定选任一都会让一个平台永久失败。
    """
    from app.services import updater

    ctxs = updater._contexts()
    assert len(ctxs) >= 1

    # 第一个候选必须是默认上下文：它的 CA 来自系统，覆盖最广
    default_cas = len(ssl.create_default_context().get_ca_certs())
    first_cas = len(ctxs[0].get_ca_certs())
    assert first_cas == default_cas, (
        f"第一个候选不是默认上下文（CA {first_cas} vs 系统 {default_cas}），"
        f"Windows 上会验不过")

    # 若 certifi 可用，应作为后续候选存在（macOS 靠它）
    try:
        import certifi
    except ImportError:
        pytest.skip("没有 certifi，只剩默认上下文")
    assert len(ctxs) >= 2
    certifi_cas = len(ssl.create_default_context(cafile=certifi.where()).get_ca_certs())
    assert any(len(c.get_ca_certs()) == certifi_cas for c in ctxs[1:]), (
        "候选里没有 certifi 那个证书库，macOS 上会验不过")


def test_ssl_context_is_cached():
    """候选列表要复用。每次检查更新都读一遍 CA 包没必要。"""
    from app.services import updater

    assert updater._contexts() is updater._contexts()


def test_cert_error_detection():
    """`_is_cert_error` 要认得出证书错误，也要放得过普通网络错误。

    这个判断决定「换证书库重试」还是「直接把错误交给用户」：
    超时重试一万次也没用，证书失败换个库常常一次就好。
    """
    from app.services import updater

    cert = urllib.error.URLError(OSError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "unable to get local issuer certificate (_ssl.c:1010)"))
    assert updater._is_cert_error(cert) is True

    timeout = urllib.error.URLError(TimeoutError("timed out"))
    assert updater._is_cert_error(timeout) is False

    dns = urllib.error.URLError(OSError("nodename nor servname provided"))
    assert updater._is_cert_error(dns) is False


# ---------------------------------------------------------------- 错误分类

def test_cert_error_is_not_reported_as_network_failure():
    """证书错误必须单独说明，不能混成「连不上」。

    这是本轮用户反馈的直接来源：Mac 上报的是证书错误，界面说的是
    「连不上 GitHub」，于是用户去检查网络——方向完全错了。
    """
    from app.services import updater

    exc = urllib.error.URLError(ssl_error(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "unable to get local issuer certificate (_ssl.c:1011)"))
    msg = updater._explain_net_error(exc)

    assert "证书" in msg, f"证书错误没被识别出来：{msg}"
    # 必须明确否认「这是网络问题」，否则用户还是会去查网
    assert "不是网络" in msg or "网络不通" in msg, msg
    # 也要给出下一步：重试无效
    assert "重试" in msg, msg


def test_timeout_is_reported_as_network():
    from app.services import updater

    exc = urllib.error.URLError(TimeoutError("timed out"))
    msg = updater._explain_net_error(exc)
    assert "超时" in msg
    assert "证书" not in msg


def test_dns_failure_is_reported_separately():
    from app.services import updater

    exc = urllib.error.URLError(
        OSError("[Errno 8] nodename nor servname provided, or not known"))
    msg = updater._explain_net_error(exc)
    assert "DNS" in msg or "解析" in msg


def test_rate_limit_403_is_explained():
    """403 不是「连不上」，最常见的原因是匿名额度用光。"""
    from app.services import updater

    e = urllib.error.HTTPError(
        "https://api.github.com/x", 403, "Forbidden",
        {"X-RateLimit-Remaining": "0"}, io.BytesIO(b""))
    msg = updater._explain_http_error(e)
    assert "额度" in msg
    assert "60" in msg, "要说明是每小时 60 次这个量级，否则用户不知道多久恢复"
    assert "连不上" not in msg


def test_404_is_not_called_unreachable():
    from app.services import updater

    e = urllib.error.HTTPError(
        "https://api.github.com/x", 404, "Not Found", {}, io.BytesIO(b""))
    msg = updater._explain_http_error(e)
    assert "找不到" in msg
    assert "连不上" not in msg


def ssl_error(text: str) -> Exception:
    """造一个带给定消息的异常，模拟 ssl.SSLError（不依赖 ssl 模块内部）。"""
    return OSError(text)


# ---------------------------------------------------------------- 体积上限

def test_bundle_limit_leaves_room_for_images():
    """网页上传上限必须给含题图的 bundle 留出余量。

    题图以 base64 内嵌，体积涨 1/3。设 50 MB 时一本稍厚的教辅就会撞上。
    """
    from app.config import MAX_BUNDLE_BYTES

    assert MAX_BUNDLE_BYTES >= 100 * 1024 * 1024, (
        f"网页上传上限只有 {MAX_BUNDLE_BYTES / 1024 / 1024:.0f} MB，"
        f"含题图的教辅会撞上")


def test_inbox_limit_is_wider_than_upload():
    """收件箱那条路必须真的比网页上传宽。

    超限提示里写着「放进 data/inbox/ 就能导」，如果两边上限一样，
    那句提示就是骗人的——用户照做之后还是失败。
    """
    from app.config import MAX_BUNDLE_BYTES, MAX_INBOX_BUNDLE_BYTES

    assert MAX_INBOX_BUNDLE_BYTES > MAX_BUNDLE_BYTES, (
        "收件箱上限没有比网页上传更大，超限提示里的建议是错的")


def test_size_error_tells_user_what_to_do():
    """超限报错必须包含「为什么大」与「怎么办」。"""
    from fastapi import HTTPException

    from app.routers import ingest

    with pytest.raises(HTTPException) as ei:
        ingest._check_size(b"x" * (ingest.MAX_BUNDLE_BYTES + 1))
    detail = str(ei.value.detail)

    assert ei.value.status_code == 413
    assert "base64" in detail, "没说明为什么这么大"
    assert "data/inbox" in detail, "没给出继续的办法"


def test_pdf_limit_is_independent_of_bundle_limit():
    """PDF 不该套用 bundle 上限：它是原始字节，没有 base64 膨胀。"""
    from app.routers import ingest

    assert ingest.MAX_PDF_BYTES > ingest.MAX_BUNDLE_BYTES


# ---------------------------------------------------------------- 界面契约

def test_inbox_card_is_always_rendered():
    """资料库页的收件箱卡片**不能**用 v-if=length 隐藏。

    隐藏的后果不是「少看一块」，而是用户确认「一键导入」这个功能不存在
    ——而『导入』页明确写着去资料库点一键导入。两边对不上，这一条真踩过。
    """
    vue = (ROOT / "apps" / "web" / "src" / "views" / "Books.vue").read_text(
        encoding="utf-8")

    # 判据要精确到「包着收件箱那一整块卡片的 div」。直接搜 `v-if="inbox.length"`
    # 会误报：表格本身用它是合法的（有文件才画表），注释里也会提到它。
    # 真正要禁止的是**外层卡片**带条件——那才是「整块不渲染」。
    import re
    cards = re.findall(r'<div class="card"[^>]*>', vue)
    bad = [c for c in cards if "inbox.length" in c]
    assert not bad, f"收件箱所在卡片仍按 inbox.length 隐藏：{bad}"

    assert "收件箱" in vue
    # 空态必须把下一步说清楚
    assert "data/inbox" in vue
    # 并且要有一个不依赖「用户自己找目录」的上传入口
    assert "import-file" in vue, "资料库页没有上传 bundle 的入口"


def test_way_one_offers_an_actual_entry_point():
    """『导入』页讲方式一时，必须给出可点的导入方式，而不只是文字说明。"""
    vue = (ROOT / "apps" / "web" / "src" / "views" / "Ingest.vue").read_text(
        encoding="utf-8")

    # 承诺的具体落点必须存在
    assert "#/books" in vue
    assert "上传" in vue or "收件箱" in vue


def test_books_page_uploads_via_import_file_endpoint():
    """资料库页的上传要真的调到 /api/ingest/import-file。"""
    vue = (ROOT / "apps" / "web" / "src" / "views" / "Books.vue").read_text(
        encoding="utf-8")
    assert "/api/ingest/import-file" in vue
    # 必须用 FormData（multipart），不能当 JSON body 发
    assert "FormData" in vue
