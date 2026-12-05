"""路径与运行配置。所有可变数据都在 data/ 下，不入 git。"""
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parents[2]

DATA_DIR = Path(os.environ.get("TIKU_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("TIKU_DB_PATH", DATA_DIR / "tiku.db"))
LIBRARY_DIR = DATA_DIR / "library"
INBOX_DIR = DATA_DIR / "inbox"
STATIC_DIR = DATA_DIR / "static"
SCHEMA_DIR = ROOT / "packages" / "schema"
SEED_DIR = ROOT / "seed"
WEB_DIST = ROOT / "apps" / "web" / "dist"
WEB_NODE_MODULES = ROOT / "apps" / "web" / "node_modules"

ASSETS_DIR = Path(os.environ.get("TIKU_ASSETS_DIR", ROOT / "assets"))
BUNDLED_KATEX = ASSETS_DIR / "katex"

API_PORT = int(os.environ.get("TIKU_PORT", "8100"))

API_HOST = "127.0.0.1"

ALLOWED_ORIGINS = [
    f"http://127.0.0.1:{API_PORT}",
    f"http://localhost:{API_PORT}",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
]

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}

MAX_IMAGE_BYTES = 2 * 1024 * 1024

MAX_BUNDLE_BYTES = 200 * 1024 * 1024

MAX_INBOX_BUNDLE_BYTES = 1024 * 1024 * 1024
IMAGE_INLINE_THRESHOLD = 256 * 1024


def ensure_dirs() -> None:
    for d in (DATA_DIR, LIBRARY_DIR, INBOX_DIR, STATIC_DIR):
        d.mkdir(parents=True, exist_ok=True)
