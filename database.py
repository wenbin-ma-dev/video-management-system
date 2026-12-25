# -*- coding: utf-8 -*-
"""
database.py — 数据库连接公共模块
================================

Web API（main.py）与命令行客户端（app.py）共用同一套 SQL Server 连接逻辑，
保证两者读写的是同一个 video_mgmt 数据库。

依赖：
    pip install pyodbc

环境变量（均为可选项，未设置时使用下面的默认值）：
    DB_SERVER                    SQL Server 地址/实例，默认 localhost\\SQLEXPRESS
    DB_NAME                      数据库名，默认 video_mgmt
    DB_USER                      SQL 登录名；不填则使用 Windows 集成认证
    DB_PASSWORD                  SQL 登录密码
    DB_TRUSTED_CONNECTION        yes/no，默认在未设置 DB_USER 时为 yes
    DB_DRIVER                    显式指定 ODBC 驱动名
    DB_ENCRYPT                   yes/no，默认 yes
    DB_TRUST_SERVER_CERTIFICATE  yes/no，默认 yes（本机自签名证书开发环境）
    DB_CONNECT_TIMEOUT           登录超时秒数，默认 5
"""

from __future__ import annotations

import os
import re
from typing import List, Optional, Tuple

# ---------------------------------------------------------------------------
# pyodbc 可选导入：缺少 pyodbc 时仍然可以 import 本模块并给出清晰报错
# ---------------------------------------------------------------------------
try:
    import pyodbc  # type: ignore
except Exception as exc:  # pragma: no cover - 取决于部署环境
    pyodbc = None  # type: ignore[assignment]
    PYODBC_IMPORT_ERROR = str(exc)
else:
    PYODBC_IMPORT_ERROR = ""

if pyodbc is not None:
    PyODBCError = pyodbc.Error  # type: ignore[misc,assignment]
else:  # 占位异常，保证 except PyODBCError 在无 pyodbc 时也能解析
    class PyODBCError(Exception):  # type: ignore[no-redef]
        pass


class DatabaseConnectionError(RuntimeError):
    """数据库连接失败，带有可安全返回给客户端/用户的说明。"""


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def env_int(name: str, default: int, minimum: int = 1, maximum: Optional[int] = None) -> int:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw) if raw else default
    except (TypeError, ValueError):
        value = default
    value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


DB_SERVER = os.getenv("DB_SERVER", r"localhost\SQLEXPRESS").strip() or r"localhost\SQLEXPRESS"
DB_NAME = os.getenv("DB_NAME", "video_mgmt").strip() or "video_mgmt"
DB_USER = os.getenv("DB_USER", "").strip()
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_TRUSTED_CONNECTION = env_bool("DB_TRUSTED_CONNECTION", not bool(DB_USER))
DB_DRIVER = os.getenv("DB_DRIVER", "").strip()

DB_ENCRYPT = "yes" if env_bool("DB_ENCRYPT", True) else "no"
DB_TRUST_SERVER_CERTIFICATE = "yes" if env_bool("DB_TRUST_SERVER_CERTIFICATE", True) else "no"
DB_CONNECT_TIMEOUT = env_int("DB_CONNECT_TIMEOUT", 5, minimum=1, maximum=60)
DB_QUERY_TIMEOUT = env_int("DB_QUERY_TIMEOUT", 30, minimum=1, maximum=600)

# 优先 18，再自动降级到 17 / Native Client / 旧版 SQL Server 驱动
KNOWN_SQL_SERVER_DRIVERS: Tuple[str, ...] = (
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "ODBC Driver 13.1 for SQL Server",
    "ODBC Driver 13 for SQL Server",
    "ODBC Driver 11 for SQL Server",
    "SQL Server Native Client 11.0",
    "SQL Server",
)


def safe_error(exc: BaseException) -> str:
    """生成可记录/返回的错误文本，屏蔽密码等敏感字段。"""
    try:
        if getattr(exc, "args", None):
            message = " | ".join(str(part) for part in exc.args if part is not None)
        else:
            message = str(exc)
    except Exception:
        message = repr(exc)
    if DB_PASSWORD:
        message = message.replace(DB_PASSWORD, "***")
    message = re.sub(r"(?i)\b(PWD|PASSWORD)\s*=\s*[^;]+", r"\1=***", message)
    message = " ".join(message.split())
    return message[:1000]


def error_hint(message: str) -> str:
    """把常见的 SQL Server 错误翻译成可执行的排错提示。"""
    text = message.lower()
    hints = (
        ("invalid object name", "表/视图/存储过程不存在，请先对 video_mgmt 执行 db_setup.sql"),
        ("could not find stored procedure", "存储过程不存在，请先执行 db_setup.sql 创建/升级数据库对象"),
        ("login failed", "登录失败，请检查 DB_USER/DB_PASSWORD，或改用 DB_TRUSTED_CONNECTION=yes"),
        ("certificate", "TLS 证书校验失败，开发环境可设置 DB_TRUST_SERVER_CERTIFICATE=yes"),
        ("tcp provider", "无法连接 SQL Server 端口，请检查实例名/端口、TCP/IP 协议和防火墙"),
        ("network-related", "SQL Server 网络连接失败，请检查服务是否启动（如 MSSQL$SQLEXPRESS）、端口和防火墙"),
        ("timeout", "数据库操作超时，请检查网络或适当调大 DB_QUERY_TIMEOUT"),
        ("permission was denied", "当前数据库账号权限不足，请授予视频相关表/视图/存储过程的相应权限"),
        ("string or binary data would be truncated", "字段内容超过数据库列长度，请缩短标题/URL/标签/描述"),
        ("im002", "未找到指定的 ODBC 驱动，请安装 ODBC Driver 18 或 17 for SQL Server"),
    )
    for needle, hint in hints:
        if needle in text:
            return hint
    return ""


def _sqlstate(exc: BaseException) -> str:
    args = getattr(exc, "args", ())
    if args and isinstance(args[0], str) and len(args[0]) == 5:
        return args[0].upper()
    return ""


def _installed_drivers() -> Optional[List[str]]:
    if pyodbc is None:
        return []
    try:
        return [str(driver) for driver in pyodbc.drivers()]
    except Exception:  # pragma: no cover
        return None


def driver_candidates() -> List[str]:
    """生成候选驱动：显式配置 > 18 > 17 > 旧版；优先保留本机已安装的驱动。"""
    ordered: List[str] = []
    if DB_DRIVER:
        ordered.append(DB_DRIVER)
    ordered.extend(KNOWN_SQL_SERVER_DRIVERS)

    deduped: List[str] = []
    seen = set()
    for driver in ordered:
        key = driver.strip().lower()
        if key and key not in seen:
            seen.add(key)
            deduped.append(driver.strip())

    installed = _installed_drivers()
    if installed is None:
        return deduped
    installed_by_lower = {driver.lower(): driver for driver in installed}
    selected: List[str] = []
    for driver in deduped:
        actual = installed_by_lower.get(driver.lower())
        if actual and actual not in selected:
            selected.append(actual)

    # 兜底：本机若有未列入已知列表的 SQL Server 驱动也加入候选
    for driver in installed:
        if "sql server" in driver.lower() and driver not in selected:
            selected.append(driver)

    if DB_DRIVER:
        actual_configured = installed_by_lower.get(DB_DRIVER.lower(), DB_DRIVER)
        if actual_configured not in selected:
            selected.insert(0, actual_configured)
    return selected


def _odbc_brace(value: str) -> str:
    value = "" if value is None else str(value)
    return "{" + value.replace("}", "}}") + "}"


def build_connection_string(driver: str) -> str:
    parts = [
        "DRIVER={" + driver.replace("}", "}}") + "}",
        "SERVER=" + _odbc_brace(DB_SERVER),
        "DATABASE=" + _odbc_brace(DB_NAME),
        "APP=" + _odbc_brace("YingjiVideoSystem"),
        "Encrypt=" + DB_ENCRYPT,
        "TrustServerCertificate=" + DB_TRUST_SERVER_CERTIFICATE,
    ]
    if DB_TRUSTED_CONNECTION:
        parts.append("Trusted_Connection=yes")
    else:
        parts.append("UID=" + _odbc_brace(DB_USER))
        parts.append("PWD=" + _odbc_brace(DB_PASSWORD))
    return ";".join(parts) + ";"


def open_connection() -> "pyodbc.Connection":
    """按候选驱动依次连接；全部失败时抛出带排错信息的 DatabaseConnectionError。"""
    if pyodbc is None:
        raise DatabaseConnectionError(
            "无法连接数据库：当前 Python 环境未安装 pyodbc。请执行 pip install pyodbc 后重试。"
            + (f"（导入错误：{PYODBC_IMPORT_ERROR}）" if PYODBC_IMPORT_ERROR else "")
        )

    if not DB_TRUSTED_CONNECTION and not DB_USER:
        raise DatabaseConnectionError(
            "数据库认证配置不完整：请设置 DB_USER/DB_PASSWORD，"
            "或设置 DB_TRUSTED_CONNECTION=yes 使用 Windows 集成认证。"
        )

    drivers = driver_candidates()
    if not drivers:
        installed = _installed_drivers()
        installed_text = "、".join(installed) if installed else "无"
        raise DatabaseConnectionError(
            "未找到可用的 SQL Server ODBC 驱动。"
            f"当前已安装驱动：{installed_text}。"
            "请安装 'ODBC Driver 18 for SQL Server' 或 'ODBC Driver 17 for SQL Server'，"
            "并注意 Python 与 ODBC 驱动的位数必须一致（64 位对 64 位）。"
        )

    failures: List[Tuple[str, BaseException]] = []
    for driver in drivers:
        try:
            conn = pyodbc.connect(
                build_connection_string(driver),
                timeout=DB_CONNECT_TIMEOUT,
                autocommit=False,
            )
            try:
                conn.timeout = DB_QUERY_TIMEOUT
            except Exception:
                pass
            return conn
        except PyODBCError as exc:
            failures.append((driver, exc))
            # 登录失败换驱动也无济于事，立即停止，避免重复失败导致账号锁定
            if _sqlstate(exc) == "28000" or "login failed" in safe_error(exc).lower():
                break
        except Exception as exc:
            failures.append((driver, exc))

    tried = "、".join(driver for driver, _ in failures) or "无"
    last_error = safe_error(failures[-1][1]) if failures else "未知错误"
    hint = error_hint(last_error)
    if not hint and failures and _sqlstate(failures[-1][1]) == "28000":
        hint = "登录失败，请检查 DB_USER/DB_PASSWORD，或改用 DB_TRUSTED_CONNECTION=yes"
    hint_text = f"{hint}。" if hint else ""
    raise DatabaseConnectionError(
        f"无法连接 SQL Server（数据库：{DB_NAME}，服务器：{DB_SERVER}）。"
        f"已尝试驱动：{tried}。{hint_text}"
        "请检查 DB_SERVER/DB_NAME/认证配置，以及 SQL Server 的 TCP/IP、端口和防火墙设置。"
        f"最后错误：{last_error}"
    )
