#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
映集 · 视频数据管理系统 Web API（整合版）
==========================================

依赖安装：
    pip install -r requirements.txt        # fastapi uvicorn pyodbc

数据库准备（PowerShell）：
    sqlcmd -S localhost\\SQLEXPRESS -E -d master -i db_setup.sql -f 65001 -b
    sqlcmd -S localhost\\SQLEXPRESS -E -d master -i seed_data.sql -f 65001 -b   # 可选：全新库的示例数据

启动：
    python main.py
    # 或：uvicorn main:app --host 0.0.0.0 --port 8000

环境变量见 database.py（DB_SERVER / DB_NAME / DB_USER / DB_PASSWORD / DB_ENCRYPT ...），
以及 HOST / PORT / LOG_LEVEL。

数据库对象约定（见 db_setup.sql）：
    dbo.[user]   (user_id, username, role, created_at)
    dbo.video    (video_id, title, description, file_path, duration, uploader_id, upload_time)
    dbo.tag      (tag_id, tag_name)
    dbo.video_tag(video_id, tag_id)                      -- 视频-标签多对多
    dbo.v_video_detail                                    -- 标签拼接视图（CLI / 报表使用）
    dbo.sp_add_video      (@title, @file_path, @duration, @uploader_id, @tag_id)   -- 单标签旧接口
    dbo.sp_add_video_web  (@title, @file_path, @description, @duration, @uploader_id, @tags)
                                                            -- 多标签接口，Web API 调用

前端页面（与本文件同目录）：
    index.html   发现页（搜索 / 标签筛选 / 加载更多）
    player.html  播放页（详情 / 多标签 / 简介）
    admin.html   内容控制台（添加 / 删除 / 概览）

说明：
    1. 所有外部输入都通过 pyodbc 参数占位符 ? 传入，绝不拼接 SQL 值。
    2. 分页使用 ROW_NUMBER()，兼容 SQL Server 2008+。
    3. 静态资源只暴露 index/admin/player 三个页面与 /videos 目录，不暴露源码与 SQL 文件。
"""

from __future__ import annotations

import logging
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Path as ApiPath, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from database import (
    DB_NAME,
    DB_SERVER,
    DatabaseConnectionError,
    PyODBCError,
    env_int,
    error_hint,
    open_connection,
    safe_error,
)

BASE_DIR = Path(__file__).resolve().parent
VIDEOS_DIR = BASE_DIR / "videos"
VIDEOS_DIR.mkdir(parents=True, exist_ok=True)

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"
if LOG_LEVEL not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "TRACE"}:
    LOG_LEVEL = "INFO"
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("video_api")


# ---------------------------------------------------------------------------
# 应用与中间件
# ---------------------------------------------------------------------------
app = FastAPI(
    title="映集 · 视频数据管理系统 Web API",
    version="2.0.0",
    description="基于 SQL Server 四表模型（user / video / tag / video_tag）的视频列表、详情、新增、删除、标签与统计接口。",
)

# allow_credentials 不能与 allow_origins=["*"] 同时启用
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
    max_age=600,
)


# ---------------------------------------------------------------------------
# 数据库会话
# ---------------------------------------------------------------------------
@contextmanager
def db_session() -> Iterator[Any]:
    """打开一个连接并在结束时回滚未提交事务、关闭连接。"""
    try:
        conn = open_connection()
    except DatabaseConnectionError as exc:
        logger.error("数据库连接失败：%s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("数据库连接初始化发生未预期异常")
        raise HTTPException(status_code=500, detail=f"数据库连接初始化失败：{safe_error(exc)}") from exc

    try:
        yield conn
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            logger.warning("关闭数据库连接失败", exc_info=True)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def _like_pattern(keyword: str) -> str:
    """转义 LIKE 通配符，保证 keyword 只做字面量模糊匹配。"""
    escaped = keyword.replace("~", "~~").replace("%", "~%").replace("_", "~_")
    return f"%{escaped}%"


def _rows_to_dicts(cursor: Any) -> List[Dict[str, Any]]:
    if not cursor.description:
        return []
    columns = [str(column[0]) for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _format_db_error(action: str, exc: BaseException) -> str:
    raw = safe_error(exc)
    hint = error_hint(raw)
    pieces = [f"{action}失败"]
    if hint:
        pieces.append(hint)
    if raw:
        pieces.append(f"数据库返回：{raw}")
    return "；".join(pieces)


def _db_http_error(action: str, exc: BaseException) -> HTTPException:
    logger.exception("%s失败：%s", action, safe_error(exc))
    return HTTPException(status_code=500, detail=_format_db_error(action, exc))


def _internal_error(action: str, exc: BaseException) -> HTTPException:
    logger.exception("%s时发生未处理异常", action)
    return HTTPException(
        status_code=500,
        detail=f"{action}失败：服务器内部错误（{type(exc).__name__}），请查看服务端日志。",
    )


def _extract_created_video_id(cursor: Any) -> Optional[int]:
    """读取存储过程返回的结果集，取出新视频 ID（兼容 video_id / id / 单列结果集）。"""
    preferred_columns = ("video_id", "new_video_id", "new_id", "id")
    while True:
        if cursor.description:
            columns = [str(column[0]).lower() for column in cursor.description]
            for row in cursor.fetchall():
                record = dict(zip(columns, row))
                for key in preferred_columns:
                    value = record.get(key)
                    if value is not None:
                        try:
                            return int(value)
                        except (TypeError, ValueError):
                            pass
                if len(columns) == 1 and row[0] is not None:
                    try:
                        return int(row[0])
                    except (TypeError, ValueError):
                        pass
        try:
            if not cursor.nextset():
                break
        except Exception:
            break
    return None


# ---------------------------------------------------------------------------
# 输入校验
# ---------------------------------------------------------------------------
_TAG_SPLIT_RE = re.compile(r"[,，、;；\n\r]+")
MAX_TAGS_PER_VIDEO = 20
MAX_TAG_LENGTH = 50


def split_tag_names(raw: Optional[str]) -> List[str]:
    """把逗号/顿号/分号分隔的标签字符串拆成去重后的标签名列表。"""
    if not raw:
        return []
    names: List[str] = []
    seen = set()
    for piece in _TAG_SPLIT_RE.split(str(raw)):
        name = " ".join(piece.split())
        if not name:
            continue
        if len(name) > MAX_TAG_LENGTH:
            raise ValueError(f"单个标签不能超过 {MAX_TAG_LENGTH} 个字符")
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    if len(names) > MAX_TAGS_PER_VIDEO:
        raise ValueError(f"一条视频最多添加 {MAX_TAGS_PER_VIDEO} 个标签")
    return names


def validate_media_url(value: str) -> str:
    """允许 http(s) 地址，或以单个 / 开头的站内地址（如 /videos/demo.mp4）。"""
    value = (value or "").strip()
    if not value:
        raise ValueError("url 不能为空")
    if any(ch.isspace() for ch in value):
        raise ValueError("url 不能包含空白字符")
    if value.startswith("/"):
        if value.startswith("//") or ".." in value or "\\" in value:
            raise ValueError("站内地址必须以单个 / 开头，且不能包含 .. 或反斜杠")
        return value
    parsed = urlparse(value)
    try:
        parsed.port  # 端口非法时 urlparse 会在访问 port 时抛 ValueError
    except ValueError:
        raise ValueError("url 端口必须是 1-65535 的整数")
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or not parsed.hostname
    ):
        raise ValueError("url 必须是有效的 http(s):// 地址，或以 / 开头的站内地址")
    return value


class VideoCreate(BaseModel):
    """POST /api/videos 的请求体。"""

    title: str = Field(..., min_length=1, max_length=200, description="视频标题，必填，1-200 个字符")
    url: str = Field(..., min_length=1, max_length=1000, description="播放地址：http(s) URL 或 / 开头的站内地址")
    tag: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="标签名列表，逗号/顿号/分号分隔，可多选",
        examples=["教学, 代码演示"],
    )
    description: Optional[str] = Field(default=None, max_length=2000, description="视频简介，可选")
    duration: int = Field(default=0, ge=0, le=864000, description="视频时长（秒），可选，默认 0")
    uploader_id: Optional[int] = Field(default=None, ge=1, description="上传者 user_id；不传则使用管理员")

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("title 不能为空或只包含空白字符")
        return value

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return validate_media_url(value)

    @field_validator("tag")
    @classmethod
    def _normalize_tag(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        names = split_tag_names(value)  # 长度/数量不合法时抛出 ValueError → 422
        return ",".join(names) if names else None

    @field_validator("description")
    @classmethod
    def _normalize_description(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None


# ---------------------------------------------------------------------------
# 异常处理器
# ---------------------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """统一输出 422，并把出错字段直接告诉前端。"""
    details = []
    for error in exc.errors():
        location = [str(part) for part in error.get("loc", ()) if part not in ("body",)]
        details.append(
            {
                "field": ".".join(location) or "body",
                "message": error.get("msg", "参数无效"),
                "type": error.get("type", "value_error"),
            }
        )
    return JSONResponse(
        status_code=422,
        content={"detail": "请求参数校验失败，请检查字段类型和必填项。", "errors": details},
    )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """最后一道防线：任何未捕获异常都返回结构化 500，而不是让进程崩溃。"""
    logger.exception("未处理异常：%s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "服务器内部错误，请查看服务端日志。"})


# ---------------------------------------------------------------------------
# SQL 片段
# ---------------------------------------------------------------------------
_TAG_CONCAT_SQL = (
    "STUFF((SELECT N', ' + t.tag_name FROM dbo.video_tag vt "
    "JOIN dbo.tag t ON t.tag_id = vt.tag_id "
    "WHERE vt.video_id = {alias}.video_id ORDER BY t.tag_name "
    "FOR XML PATH(''), TYPE).value('.', 'NVARCHAR(MAX)'), 1, 2, N'')"
)


def _resolve_uploader(cursor: Any, uploader_id: Optional[int]) -> Any:
    """返回 (user_id, username)。未指定时优先选择 admin 角色的用户。"""
    if uploader_id is not None:
        cursor.execute("SELECT user_id, username FROM dbo.[user] WHERE user_id = ?", (uploader_id,))
        row = cursor.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"上传者不存在：user_id={uploader_id}")
        return int(row[0]), str(row[1])

    cursor.execute("SELECT TOP 1 user_id, username FROM dbo.[user] WHERE role = N'admin' ORDER BY user_id")
    row = cursor.fetchone()
    if row is None:
        cursor.execute("SELECT TOP 1 user_id, username FROM dbo.[user] ORDER BY user_id")
        row = cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=500, detail="数据库中没有用户，请先执行 db_setup.sql 初始化基础数据")
    return int(row[0]), str(row[1])


# ---------------------------------------------------------------------------
# API 路由
# ---------------------------------------------------------------------------
@app.get("/api/videos", summary="分页查询视频（支持标签筛选 + 关键字搜索）")
def list_videos(
    offset: int = Query(0, ge=0, description="跳过的记录数，从 0 开始"),
    limit: int = Query(20, ge=1, le=100, description="每页条数，1-100"),
    tag: Optional[str] = Query(None, max_length=50, description="按标签名精确筛选"),
    keyword: Optional[str] = Query(None, max_length=100, description="按标题/简介/上传者模糊搜索"),
) -> Dict[str, Any]:
    where_clauses: List[str] = []
    params: List[Any] = []

    clean_tag = (tag or "").strip()
    if clean_tag:
        where_clauses.append(
            "EXISTS (SELECT 1 FROM dbo.video_tag vt JOIN dbo.tag t ON t.tag_id = vt.tag_id "
            "WHERE vt.video_id = v.video_id AND t.tag_name = ?)"
        )
        params.append(clean_tag)

    clean_keyword = (keyword or "").strip()
    if clean_keyword:
        # 值走参数占位符；~ 作为 ESCAPE，避免用户输入的 % / _ 变成通配符
        where_clauses.append(
            "(v.title LIKE ? ESCAPE '~' OR ISNULL(v.description, N'') LIKE ? ESCAPE '~' "
            "OR u.username LIKE ? ESCAPE '~')"
        )
        pattern = _like_pattern(clean_keyword)
        params.extend([pattern, pattern, pattern])

    from_sql = " FROM dbo.video v JOIN dbo.[user] u ON u.user_id = v.uploader_id"
    where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    count_sql = "SELECT COUNT_BIG(*) AS total" + from_sql + where_sql
    data_sql = (
        "WITH page_src AS ("
        "SELECT v.video_id, v.title, v.file_path, v.description, v.duration, "
        "v.uploader_id, u.username, v.upload_time, "
        "ROW_NUMBER() OVER (ORDER BY v.upload_time DESC, v.video_id DESC) AS rn"
        + from_sql
        + where_sql
        + ") "
        "SELECT p.video_id AS id, p.title, p.file_path AS url, p.description, p.duration, "
        "p.uploader_id, p.username AS uploader, "
        "CONVERT(varchar(19), p.upload_time, 120) AS upload_time, "
        + _TAG_CONCAT_SQL.format(alias="p")
        + " AS tag "
        "FROM page_src p WHERE p.rn > ? AND p.rn <= ? ORDER BY p.rn"
    )

    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                cursor.execute(count_sql, tuple(params))
                count_row = cursor.fetchone()
                total = int(count_row[0]) if count_row and count_row[0] is not None else 0

                cursor.execute(data_sql, tuple(params + [offset, offset + limit]))
                items = _rows_to_dicts(cursor)
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("查询视频列表", exc) from exc
    except Exception as exc:
        raise _internal_error("查询视频列表", exc) from exc

    return {
        "items": items,
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": (offset + len(items)) < total,
    }


@app.get("/api/tags", summary="获取全部标签（tag 表）")
def list_tags() -> Dict[str, Any]:
    sql = "SELECT tag_name FROM dbo.tag ORDER BY tag_name"
    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql)
                raw_tags = [str(row[0]).strip() for row in cursor.fetchall() if row[0] is not None]
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("查询标签列表", exc) from exc
    except Exception as exc:
        raise _internal_error("查询标签列表", exc) from exc

    tags: List[str] = []
    seen = set()
    for tag_value in raw_tags:
        if tag_value and tag_value not in seen:
            seen.add(tag_value)
            tags.append(tag_value)
    return {"tags": tags, "total": len(tags)}


@app.get("/api/users", summary="获取全部用户（上传者下拉框使用）")
def list_users() -> Dict[str, Any]:
    sql = "SELECT user_id AS id, username, role FROM dbo.[user] ORDER BY user_id"
    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql)
                users = _rows_to_dicts(cursor)
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("查询用户列表", exc) from exc
    except Exception as exc:
        raise _internal_error("查询用户列表", exc) from exc
    return {"users": users, "total": len(users)}


@app.get("/api/stats", summary="数据概览（按标签/上传者分布）")
def get_stats() -> Dict[str, Any]:
    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT COUNT_BIG(*), COALESCE(SUM(duration), 0) FROM dbo.video")
                row = cursor.fetchone()
                video_count = int(row[0]) if row else 0
                total_duration = int(row[1]) if row and row[1] is not None else 0

                cursor.execute("SELECT COUNT(*) FROM dbo.tag")
                tag_count = int(cursor.fetchone()[0])

                cursor.execute("SELECT COUNT(*) FROM dbo.[user]")
                user_count = int(cursor.fetchone()[0])

                cursor.execute(
                    "SELECT t.tag_name, COUNT(vt.video_id) AS video_count "
                    "FROM dbo.tag t LEFT JOIN dbo.video_tag vt ON vt.tag_id = t.tag_id "
                    "GROUP BY t.tag_name ORDER BY video_count DESC, t.tag_name ASC"
                )
                by_tag = [{"tag": str(r[0]), "count": int(r[1])} for r in cursor.fetchall()]

                cursor.execute(
                    "SELECT u.username, COUNT(v.video_id) AS video_count "
                    "FROM dbo.[user] u LEFT JOIN dbo.video v ON v.uploader_id = u.user_id "
                    "GROUP BY u.username ORDER BY video_count DESC, u.username ASC"
                )
                by_uploader = [{"uploader": str(r[0]), "count": int(r[1])} for r in cursor.fetchall()]
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("查询数据统计", exc) from exc
    except Exception as exc:
        raise _internal_error("查询数据统计", exc) from exc

    return {
        "videos": video_count,
        "tags": tag_count,
        "users": user_count,
        "total_duration": total_duration,
        "by_tag": by_tag,
        "by_uploader": by_uploader,
    }


@app.get("/api/videos/{video_id}", summary="获取单个视频详情")
def get_video(video_id: int = ApiPath(..., ge=1, description="视频 ID")) -> Dict[str, Any]:
    sql = (
        "SELECT v.video_id AS id, v.title, v.file_path AS url, v.description, v.duration, "
        "v.uploader_id, u.username AS uploader, "
        "CONVERT(varchar(19), v.upload_time, 120) AS upload_time, "
        + _TAG_CONCAT_SQL.format(alias="v")
        + " AS tag "
        "FROM dbo.video v JOIN dbo.[user] u ON u.user_id = v.uploader_id WHERE v.video_id = ?"
    )
    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql, (video_id,))
                row = cursor.fetchone()
                if row is None:
                    raise HTTPException(status_code=404, detail=f"视频不存在：id={video_id}")
                columns = [str(column[0]) for column in cursor.description]
                item = dict(zip(columns, row))
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("查询视频详情", exc) from exc
    except Exception as exc:
        raise _internal_error("查询视频详情", exc) from exc

    return item


@app.post("/api/videos", status_code=201, summary="新增视频（写入 video + tag + video_tag）")
def create_video(payload: VideoCreate) -> Dict[str, Any]:
    tag_names = split_tag_names(payload.tag)
    tags_value = ",".join(tag_names) if tag_names else None
    call_sql = "{CALL [dbo].[sp_add_video_web] (?, ?, ?, ?, ?, ?)}"

    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                uploader_id, uploader_name = _resolve_uploader(cursor, payload.uploader_id)
                # 参数顺序：@title, @file_path, @description, @duration, @uploader_id, @tags
                cursor.execute(
                    call_sql,
                    (
                        payload.title,
                        payload.url,
                        payload.description,
                        payload.duration,
                        uploader_id,
                        tags_value,
                    ),
                )
                new_video_id = _extract_created_video_id(cursor)
            conn.commit()
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("新增视频", exc) from exc
    except Exception as exc:
        raise _internal_error("新增视频", exc) from exc

    return {
        "success": True,
        "message": "视频添加成功",
        "video_id": new_video_id,
        "tag": tags_value,
        "uploader_id": uploader_id,
        "uploader": uploader_name,
    }


@app.delete("/api/videos/{video_id}", summary="删除视频（video_tag 级联删除）")
def delete_video(video_id: int = ApiPath(..., ge=1, description="视频 ID")) -> Dict[str, Any]:
    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1 FROM dbo.video WHERE video_id = ?", (video_id,))
                if cursor.fetchone() is None:
                    raise HTTPException(status_code=404, detail=f"视频不存在：id={video_id}")
                cursor.execute("DELETE FROM dbo.video WHERE video_id = ?", (video_id,))
            conn.commit()
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("删除视频", exc) from exc
    except Exception as exc:
        raise _internal_error("删除视频", exc) from exc

    return {"success": True, "message": "视频已删除", "id": video_id}


@app.get("/api/health", summary="健康检查")
def health_check() -> Dict[str, Any]:
    try:
        with db_session() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _db_http_error("数据库健康检查", exc) from exc
    except Exception as exc:
        raise _internal_error("数据库健康检查", exc) from exc
    return {"status": "ok", "database": "connected", "server": DB_SERVER, "name": DB_NAME}


# ---------------------------------------------------------------------------
# 前端页面与本地视频静态资源
# ---------------------------------------------------------------------------
def _page(filename: str) -> FileResponse:
    path = BASE_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"页面不存在：{filename}")
    return FileResponse(str(path), media_type="text/html")


@app.get("/", include_in_schema=False)
def index_page() -> FileResponse:
    return _page("index.html")


@app.get("/index.html", include_in_schema=False)
def index_page_alias() -> FileResponse:
    return _page("index.html")


@app.get("/admin.html", include_in_schema=False)
def admin_page() -> FileResponse:
    return _page("admin.html")


@app.get("/player.html", include_in_schema=False)
def player_page() -> FileResponse:
    return _page("player.html")


app.mount("/videos", StaticFiles(directory=str(VIDEOS_DIR)), name="videos")


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = env_int("PORT", 8000, minimum=1, maximum=65535)
    uvicorn.run(app, host=host, port=port, log_level=LOG_LEVEL.lower())
