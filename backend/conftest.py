"""pytest 根配置：为 src.settings 提供默认环境变量。

纯规则测试不依赖数据库；API 集成测试会自行探测本地 Postgres/Redis，
不可用时跳过。
"""

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://studio:pw@127.0.0.1:15432/workbench",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("JWT_SECRET", "pytest_local_secret_" + "z" * 48)
os.environ.setdefault("JWT_ISSUER", "pytest-yangfan")
os.environ.setdefault("SEED_DEMO", "true")
