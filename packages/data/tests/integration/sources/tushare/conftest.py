"""tushare 集成测试共享构造（票 local-017）.

Token 解析与 transport 设置在此单源：env 优先、keyring 兜底（仅运行期
调用——collection 期在 macOS 非交互会话会阻塞等钥匙串授权，#222）；
transport 走代理 HTTP_BASE_URL（本仓 tushare 全部经代理访问，用户裁定
2026-11-15；代理 token 直连 api.tushare.pro 必报「您的token不对」，
local-002/003 的 setup error 根因即此）。
"""

from __future__ import annotations

import os

import pytest
from ditto_data.config import DataSourceSettings

PROXY_BASE_URL_DEFAULT = "https://t.xiaodefa.top/"


def _keyring_token() -> str | None:
    import keyring

    try:
        return keyring.get_password("tushare", "token")
    except Exception:  # keyring 后端不可用（无头 CI）视同未配置，skip 而非 error
        return None


def resolve_tushare_token() -> str | None:
    """env TUSHARE_TOKEN 优先，其次 keyring；均缺返回 None."""
    if token := os.environ.get("TUSHARE_TOKEN"):
        return token
    return _keyring_token()


def integration_settings(token: str) -> DataSourceSettings:
    """集成测试统一代理 transport（HTTP_BASE_URL 可覆盖默认代理）."""
    return DataSourceSettings(
        tushare_token=token,
        http_base_url=os.environ.get("HTTP_BASE_URL", PROXY_BASE_URL_DEFAULT),
    )


def require_tushare_token() -> str:
    """返回可用 token；无 token 环境 skip（套件 exit 0）."""
    token = resolve_tushare_token()
    if not token:
        pytest.skip("TUSHARE_TOKEN not set (env or keyring)")
    return token
