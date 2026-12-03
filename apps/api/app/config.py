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

# 随包分发的静态资源。免安装包里没有 node_modules（75 MB，构建期依赖），
# 但 PDF 导出要用 KaTeX 的 CSS / 字体 / katex.min.js，所以打包时把它们
# 单独放一份到 `<包>/assets/katex/`。源码运行时这个目录不存在，
# 回落到 node_modules，两条路径都可用。
ASSETS_DIR = Path(os.environ.get("TIKU_ASSETS_DIR", ROOT / "assets"))
BUNDLED_KATEX = ASSETS_DIR / "katex"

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

# 单图大小上限。图片会被 base64 内嵌进 bundle，也会落进资料库。
MAX_IMAGE_BYTES = 2 * 1024 * 1024                    # 单图 2 MB

# 单个 bundle 的大小上限。
#
# **这个值必须留足余量，不能按"通常多大"来定。** 题图以 data_url 形式内嵌
# （见 services/bridge.py 的说明），base64 会让原始字节涨 1/3；一本带图的
# 教辅拆出来经常几十 MB，整册课本的扫描件更大。早先设 50 MB，一本稍厚的
# 教辅就会撞上，而报错只有一句「bundle 超过 50 MB 上限」——用户既不知道
# 为什么会这么大，也不知道该怎么办。
#
# 现在放到 200 MB。这个数字的约束来自内存而不是磁盘：`POST /api/ingest/import`
# 会把整个 body 读进内存（`await request.body()`），一条 200 MB 的请求在
# 解码成 JSON 后峰值可能到 600 MB 以上。单机单人使用可以接受，再大就该
# 走「放进 data/inbox/ 再导入」那条路——那条路是流式读文件的。
MAX_BUNDLE_BYTES = 200 * 1024 * 1024                 # 单 bundle 200 MB

# 收件箱（data/inbox/）导入的上限更宽：它是从本地磁盘读文件，不经 HTTP body，
# 不需要把整份内容先塞进内存两次。整册课本级的拆解产物走这条路最稳。
MAX_INBOX_BUNDLE_BYTES = 1024 * 1024 * 1024          # 单文件 1 GB
# 图片落文件阈值：超过则写到 data/library，库里只存路径
IMAGE_INLINE_THRESHOLD = 256 * 1024


def ensure_dirs() -> None:
    for d in (DATA_DIR, LIBRARY_DIR, INBOX_DIR, STATIC_DIR):
        d.mkdir(parents=True, exist_ok=True)
