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

API_PORT = int(os.environ.get("TIKU_PORT", "8100"))

# 导入大小限制
MAX_IMAGE_BYTES = 2 * 1024 * 1024                    # 单图 2 MB
MAX_BUNDLE_BYTES = 50 * 1024 * 1024                  # 单 bundle 50 MB
# 图片落文件阈值：超过则写到 data/library，库里只存路径
IMAGE_INLINE_THRESHOLD = 256 * 1024


def ensure_dirs() -> None:
    for d in (DATA_DIR, LIBRARY_DIR, INBOX_DIR, STATIC_DIR):
        d.mkdir(parents=True, exist_ok=True)
