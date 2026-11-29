"""路径与运行配置。所有可变数据都在 data/ 下，不入 git。"""
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent            # apps/api/app
ROOT = APP_DIR.parents[2]                            # 仓库根目录

DATA_DIR = Path(os.environ.get("TIKU_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("TIKU_DB_PATH", DATA_DIR / "tiku.db"))
LIBRARY_DIR = DATA_DIR / "library"                   # 原件与题目图存放处（私有）
INBOX_DIR = DATA_DIR / "inbox"                       # Agent 拆解产物投递处
STATIC_DIR = DATA_DIR / "static"                     # KaTeX 等前端静态资源副本
SCHEMA_DIR = ROOT / "packages" / "schema"
SEED_DIR = ROOT / "seed"
WEB_DIST = ROOT / "apps" / "web" / "dist"
WEB_NODE_MODULES = ROOT / "apps" / "web" / "node_modules"

# 随包分发的 KaTeX 资源（CSS + 字体 + katex.min.js）。
#
# 为什么要单独一份：免安装包里没有 `apps/web/node_modules`（那是构建期依赖，
# 75 MB，装完就该扔）。而 PDF 导出需要把 katex.min.js 内联进打印视图、
# 需要 CSS 与字体才能把公式画对——缺了它们不会报错，只会**静默退化成
# 纯文本**，用户看到的是 `$x^2$` 而不是渲染好的公式。
# 所以打包时把 katex 的 dist 精简版（277 KB：CSS + 20 个 woff2）放进
# `assets/katex/`，这里作为**第一优先级**的查找位置。
BUNDLED_ASSETS = Path(os.environ.get("TIKU_ASSETS_DIR", ROOT / "assets"))
KATEX_BUNDLED = BUNDLED_ASSETS / "katex"

API_PORT = int(os.environ.get("TIKU_PORT", "8100"))

# 监听地址。**刻意写死回环，不提供任何环境变量覆盖。**
#
# 这是一个单人本地工具：题库、题图、API key 全在同一台机器上，没有任何账号体系。
# 一旦监听 0.0.0.0，同网段的任何设备（包括访客的手机、智能家居、
# 被攻陷的 IoT 设备）都能直接调用全部写接口，还能改 LLM 的 base_url 把
# 真实 API key 发到外部服务器。
#
# 本系统的使用方式是「每台电脑各跑一份、题库只存本地」。跨机共享题库靠
# 导出 bundle 文件、拷到另一台再导入，**不需要**任何一台机器对外提供
# HTTP 服务。因此这里不提供「从别的设备访问」的用法：那个需求应当用文件
# 交换来满足，而不是把服务暴露到网络上。
API_HOST = "127.0.0.1"

# 浏览器允许访问的来源。前端是同源部署（FastAPI 直接挂 apps/web/dist），
# 正常情况下**根本不需要 CORS**：同源请求不触发预检。
# 这份列表只服务一个真实场景：vite dev server（5173）代理外的直连调试。
# 绝不用 ["*"]：那等于允许任意网页读本机数据。
ALLOWED_ORIGINS = [
    f"http://127.0.0.1:{API_PORT}",
    f"http://localhost:{API_PORT}",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
]

# 允许的 Host 头（**裸主机名，不含方括号**）。这是回环部署下最关键的一道防线。
#
# 只绑 127.0.0.1 挡不住 DNS rebinding：恶意页面把 evil.com 解析到 127.0.0.1，
# 浏览器就认为目标与页面同源，于是把请求发到本机服务上，并且能读回响应。
# 此时 TCP 源地址确实是 127.0.0.1，靠「来源 IP」判据完全看不出异常。
# 唯一可靠的信号是 Host 头——浏览器按 URL 里的域名填写，DNS rebinding 时
# 它就是 evil.com。因此必须只接受下面这几个名字。
#
# IPv6 写成 `::1`（不带方括号）：`security._split_host` 会剥掉方括号再比。
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}

# 导入大小限制
MAX_IMAGE_BYTES = 2 * 1024 * 1024                    # 单图 2 MB
MAX_BUNDLE_BYTES = 50 * 1024 * 1024                  # 单 bundle 50 MB
# 图片落文件阈值：超过则写到 data/library，库里只存路径
IMAGE_INLINE_THRESHOLD = 256 * 1024


def ensure_dirs() -> None:
    for d in (DATA_DIR, LIBRARY_DIR, INBOX_DIR, STATIC_DIR):
        d.mkdir(parents=True, exist_ok=True)
