# -*- coding: utf-8 -*-
"""
ai_routes.py — AI 增强路由（并入主服务 main.py）
================================================

由原独立服务 main_ai.py 拆分而来，统一挂载到主 FastAPI 应用（默认 8000 端口）：

维度一（语义检索）:
    GET  /api/search/semantic       SQL 词法 + 向量余弦 + 片段向量 + RRF 混合重排
    POST /api/rag/ask               抽取式 RAG：返回带片段摘录与视频引用的答案
维度二（库内智能）:
    POST /api/videos/ai             写入视频 + 字幕片段，并由触发器投递 AI 任务
    POST /api/ai/worker/run         消费任务队列（原子认领、失败回滚、审计）
    GET  /api/ai/tasks              查看任务队列
    POST /api/ai/reindex            为缺失向量/片段向量的视频重新排队
维度三（智能体记忆）:
    POST /api/memories              写入记忆（同 key 自动递增版本、停用旧版本）
    GET  /api/memories              查询活跃记忆 / 历史版本
    POST /api/memories/{id}/rollback 回滚到指定历史版本（保留完整历史并写审计）
维度四（自治与可观测）:
    GET  /api/observability/dashboard
    GET  /api/observability/audits
    POST /api/observability/feedback

所有 SQL 值均通过 ? 占位符传入；仅固定的表名/列名与受控的整数 TOP 值拼接。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Dict, Iterator, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator

from ai_engine import cosine_similarity, get_embedding_provider, hybrid_rank
from database import (
    DatabaseConnectionError,
    PyODBCError,
    error_hint,
    open_connection,
    safe_error,
)
from in_db_worker import process_pending_tasks
from validators import split_tag_names, validate_media_url

logger = logging.getLogger("video_ai")
router = APIRouter()


# ---------------------------------------------------------------------------
# 数据库会话与错误格式
# ---------------------------------------------------------------------------
@contextmanager
def _db_session() -> Iterator[Any]:
    try:
        conn = open_connection()
    except DatabaseConnectionError as exc:
        logger.error("AI 模块数据库连接失败：%s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("AI 模块数据库连接初始化异常")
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
            logger.warning("关闭 AI 模块数据库连接失败", exc_info=True)


def _ai_db_error(action: str, exc: BaseException) -> HTTPException:
    raw = safe_error(exc)
    hint = error_hint(raw)
    if "invalid object name" in raw.lower():
        hint = "AI 相关表/视图/存储过程不存在，请先对 video_mgmt 执行 db_setup_ai.sql"
    pieces = [f"{action}失败"]
    if hint:
        pieces.append(hint)
    if raw:
        pieces.append(f"数据库返回：{raw}")
    logger.error("%s失败：%s", action, raw)
    return HTTPException(status_code=500, detail="；".join(pieces))


def _internal_ai_error(action: str, exc: BaseException) -> HTTPException:
    logger.exception("%s时发生未处理异常", action)
    return HTTPException(
        status_code=500,
        detail=f"{action}失败：服务器内部错误（{type(exc).__name__}），请查看服务端日志。",
    )


def _drain(cursor: Any) -> None:
    """丢弃存储过程可能存在的后续空结果集，保证同一游标可以继续执行下一条语句。"""
    try:
        while cursor.nextset():
            pass
    except Exception:
        pass


def _json_loads_safe(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _fmt_dt(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat(sep=" ")
        except Exception:
            pass
    return str(value)


def _json_number(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    return value


def invalidate_search_cache(cursor: Any) -> None:
    """清空语义检索缓存（视频新增/删除、AI 结果回写后调用）；AI 表未安装时静默跳过。"""
    try:
        cursor.execute("SELECT OBJECT_ID(N'dbo.ai_mv_query_cache', N'U')")
        row = cursor.fetchone()
        if row and row[0] is not None:
            cursor.execute("DELETE FROM dbo.ai_mv_query_cache")
    except Exception:
        logger.warning("清理 AI 搜索缓存失败（已忽略）", exc_info=True)


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------
class VideoAICreate(BaseModel):
    """POST /api/videos/ai 的请求体。"""

    title: str = Field(..., min_length=1, max_length=200)
    url: str = Field(..., min_length=1, max_length=500)
    description: str = Field(default="", max_length=2000)
    duration: int = Field(default=0, ge=0, le=864000)
    uploader_id: Optional[int] = Field(default=None, ge=1)
    tags: str = Field(default="", max_length=4000)
    transcript: Optional[str] = Field(default=None, max_length=100000)
    run_worker_now: bool = True

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("title 不能为空或只包含空白字符")
        return value

    @field_validator("url")
    @classmethod
    def _clean_url(cls, value: str) -> str:
        return validate_media_url(value)

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: str) -> str:
        return ",".join(split_tag_names(value))

    @field_validator("transcript")
    @classmethod
    def _clean_transcript(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None


class MemoryCreate(BaseModel):
    memory_key: str = Field(..., min_length=1, max_length=120)
    scope: str = Field(default="shared", pattern="^(user|shared|system)$")
    owner_user_id: Optional[int] = Field(default=None, ge=1)
    memory_type: str = Field(default="fact", pattern="^(preference|fact|episode|clip_recipe)$")
    content: str = Field(..., min_length=1, max_length=4000)
    metadata: Optional[Dict[str, Any]] = None
    source_video_id: Optional[int] = Field(default=None, ge=1)

    @field_validator("memory_key")
    @classmethod
    def _clean_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("memory_key 不能为空或只包含空白字符")
        return value

    @field_validator("content")
    @classmethod
    def _clean_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("content 不能为空或只包含空白字符")
        return value

    @model_validator(mode="after")
    def _check_scope_owner(self) -> "MemoryCreate":
        if self.scope == "user" and self.owner_user_id is None:
            raise ValueError("scope=user 时必须提供 owner_user_id")
        return self


class RagAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    top_k: int = Field(default=3, ge=1, le=10)
    tag: Optional[str] = Field(default=None, max_length=50)

    @field_validator("question")
    @classmethod
    def _clean_question(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question 不能为空或只包含空白字符")
        return value

    @field_validator("tag")
    @classmethod
    def _clean_tag(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None


class FeedbackRequest(BaseModel):
    trace_id: str = Field(..., min_length=1, max_length=64)
    score: int = Field(..., ge=1, le=5)
    comment: Optional[str] = Field(default=None, max_length=500)

    @field_validator("trace_id")
    @classmethod
    def _clean_trace(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("trace_id 不能为空")
        return value

    @field_validator("comment")
    @classmethod
    def _clean_comment(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None


# ---------------------------------------------------------------------------
# 通用内部工具
# ---------------------------------------------------------------------------
def _query_hash(q: str, tag: Optional[str], limit: int, model_name: str) -> str:
    raw = f"{q.strip().lower()}|{(tag or '').strip().lower()}|{limit}|{model_name}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _record_audit(
    cursor: Any,
    trace_id: str,
    action_type: str,
    actor_type: str,
    query_text: Optional[str],
    model_name: str,
    selected_ids: List[int],
    cache_hit: bool,
    latency_ms: int,
    reasoning_summary: str,
    candidates_json: Optional[str] = None,
) -> None:
    cursor.execute(
        """
        INSERT INTO dbo.ai_audit_log
            (trace_id, action_type, actor_type, query_text, model_name, candidates_json,
             selected_ids_json, cache_hit, latency_ms, reasoning_summary)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        trace_id,
        action_type,
        actor_type,
        query_text,
        model_name,
        candidates_json,
        json.dumps(selected_ids),
        1 if cache_hit else 0,
        latency_ms,
        reasoning_summary,
    )


def _fetch_default_uploader_id(cursor: Any) -> int:
    cursor.execute("SELECT TOP 1 user_id FROM dbo.[user] WHERE role = N'admin' ORDER BY user_id ASC")
    row = cursor.fetchone()
    if row:
        return int(row[0])
    cursor.execute("SELECT TOP 1 user_id FROM dbo.[user] ORDER BY user_id ASC")
    row = cursor.fetchone()
    if not row:
        raise HTTPException(status_code=400, detail="系统中没有可用用户，请先初始化 dbo.[user]。")
    return int(row[0])


def _resolve_uploader(cursor: Any, uploader_id: Optional[int]) -> int:
    if uploader_id is None:
        return _fetch_default_uploader_id(cursor)
    cursor.execute("SELECT 1 FROM dbo.[user] WHERE user_id = ?", uploader_id)
    if cursor.fetchone() is None:
        raise HTTPException(status_code=404, detail=f"上传者不存在：user_id={uploader_id}")
    return int(uploader_id)


def _question_terms(question: str) -> List[str]:
    text = (question or "").lower()
    terms = set(re.findall(r"[a-z0-9_]+", text))
    for seg in re.findall(r"[\u4e00-\u9fff]+", text):
        for n in (2, 3):
            for i in range(max(0, len(seg) - n + 1)):
                terms.add(seg[i : i + n])
    return list(terms)


def _best_snippet(question: str, chunks: List[str], description: str) -> str:
    """从字幕片段中挑出与问题词面重叠最高的一段作为 RAG 证据摘录。"""
    terms = _question_terms(question)
    best_text = ""
    best_score = -1
    for text in chunks:
        norm = (text or "").strip()
        if not norm:
            continue
        score = sum(1 for term in terms if term in norm.lower())
        if score > best_score:
            best_score = score
            best_text = norm
    if not best_text:
        best_text = (description or "").strip()
    best_text = re.sub(r"\s+", " ", best_text).strip()
    return best_text[:220] + ("…" if len(best_text) > 220 else "")


# ---------------------------------------------------------------------------
# 维度一：语义检索内核
# ---------------------------------------------------------------------------
def _run_semantic_search(
    q: str,
    tag: Optional[str],
    limit: int,
    use_cache: bool,
    action_type: str = "semantic_search",
    include_snippets: bool = False,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    trace_id = f"{'rag' if action_type == 'rag_ask' else 'srch'}-{uuid.uuid4().hex[:12]}"
    provider = get_embedding_provider()
    model_name = provider.model_name

    q_clean = q.strip()
    tag_clean = tag.strip() if tag else None
    if not q_clean:
        raise HTTPException(status_code=422, detail="查询词 q 不能为空或只包含空白字符。")
    q_hash = _query_hash(q_clean, tag_clean, limit, model_name)

    try:
        with _db_session() as conn:
            cur = conn.cursor()

            # 维度四：优先命中语义查询主动物化视图缓存（仅普通语义检索走缓存）
            if use_cache and action_type == "semantic_search":
                cur.execute(
                    """
                    SELECT cache_id, result_json
                    FROM dbo.ai_mv_query_cache
                    WHERE query_hash = ? AND expires_at > SYSUTCDATETIME()
                    """,
                    q_hash,
                )
                cached = cur.fetchone()
                if cached:
                    cached_items = _json_loads_safe(cached[1])
                    if isinstance(cached_items, list):
                        cache_id = int(cached[0])
                        cur.execute(
                            "UPDATE dbo.ai_mv_query_cache SET hit_count = hit_count + 1, "
                            "last_hit_at = SYSUTCDATETIME() WHERE cache_id = ?",
                            cache_id,
                        )
                        latency_ms = int((time.perf_counter() - t0) * 1000)
                        selected = [
                            int(x["video_id"])
                            for x in cached_items
                            if isinstance(x, dict) and "video_id" in x
                        ]
                        _record_audit(
                            cur,
                            trace_id,
                            action_type,
                            "api",
                            q_clean,
                            model_name,
                            selected,
                            True,
                            latency_ms,
                            "命中主动物化视图缓存",
                        )
                        conn.commit()
                        return {
                            "trace_id": trace_id,
                            "query": q_clean,
                            "tag": tag_clean,
                            "limit": limit,
                            "model": model_name,
                            "cache_hit": True,
                            "latency_ms": latency_ms,
                            "items": cached_items,
                        }

            query_vec = provider.embed(q_clean)

            params: List[Any] = [model_name]
            where_clause = ""
            if tag_clean:
                where_clause = """
                WHERE EXISTS (
                    SELECT 1 FROM dbo.video_tag vt
                    JOIN dbo.tag t ON vt.tag_id = t.tag_id
                    WHERE vt.video_id = v.video_id AND t.tag_name = ?
                )
                """
                params.append(tag_clean)

            cur.execute(
                f"""
                SELECT v.video_id, v.title, ISNULL(v.description, N''), v.file_path, v.duration,
                       u.username,
                       STUFF((
                           SELECT N',' + t.tag_name
                           FROM dbo.video_tag vt
                           JOIN dbo.tag t ON vt.tag_id = t.tag_id
                           WHERE vt.video_id = v.video_id
                           ORDER BY t.tag_name
                           FOR XML PATH(''), TYPE
                       ).value('.', 'NVARCHAR(MAX)'), 1, 1, N'') AS tags,
                       e.vector_json
                FROM dbo.video v
                JOIN dbo.[user] u ON v.uploader_id = u.user_id
                LEFT JOIN dbo.video_embedding e
                       ON e.video_id = v.video_id AND e.model_name = ?
                {where_clause}
                """,
                *params,
            )
            rows = cur.fetchall()
            candidates: List[Dict[str, Any]] = [
                {
                    "video_id": int(r[0]),
                    "title": r[1] or "",
                    "description": r[2] or "",
                    "file_path": r[3] or "",
                    "duration": int(r[4] or 0),
                    "uploader": r[5] or "",
                    "tags": r[6] or "",
                    "vector_json": r[7],
                }
                for r in rows
            ]

            # 时间片段级向量：每个视频取与查询最相似的片段分
            chunk_scores: Dict[int, float] = {}
            cur.execute("SELECT video_id, vector_json FROM dbo.video_chunk WHERE vector_json IS NOT NULL")
            for vid, c_vec_json in cur.fetchall():
                try:
                    c_vec = json.loads(c_vec_json)
                    sim = max(0.0, cosine_similarity(query_vec, c_vec))
                    vid_i = int(vid)
                    if sim > chunk_scores.get(vid_i, 0.0):
                        chunk_scores[vid_i] = sim
                except (TypeError, ValueError):
                    continue

            ranked = hybrid_rank(q_clean, query_vec, candidates, chunk_scores=chunk_scores)[:limit]
            items: List[Dict[str, Any]] = [
                {
                    "video_id": rv.video["video_id"],
                    "title": rv.video["title"],
                    "description": rv.video["description"],
                    "file_path": rv.video["file_path"],
                    "duration": rv.video["duration"],
                    "uploader": rv.video["uploader"],
                    "tags": rv.video["tags"],
                    "score": rv.final_score,
                    "score_breakdown": {
                        "vector": rv.vector_score,
                        "lexical": rv.lexical_score,
                        "chunk": rv.chunk_score,
                        "rrf": rv.rrf_score,
                    },
                    "matched_reason": rv.matched_reason,
                }
                for rv in ranked
            ]

            # RAG：为每条结果附上最相关的字幕片段摘录
            if include_snippets and items:
                video_ids = [int(x["video_id"]) for x in items]
                placeholders = ",".join("?" for _ in video_ids)
                cur.execute(
                    f"""
                    SELECT video_id, chunk_text
                    FROM dbo.video_chunk
                    WHERE video_id IN ({placeholders})
                    ORDER BY video_id, chunk_index
                    """,
                    *video_ids,
                )
                grouped: Dict[int, List[str]] = {}
                for vid, chunk_text in cur.fetchall():
                    grouped.setdefault(int(vid), []).append(chunk_text or "")
                for item in items:
                    item["snippet"] = _best_snippet(
                        q_clean,
                        grouped.get(int(item["video_id"]), []),
                        item.get("description", ""),
                    )

            # 写入/刷新缓存（TTL 10 分钟；新增/删除/Worker 回写会自动清空缓存）
            if action_type == "semantic_search":
                items_json = json.dumps(items, ensure_ascii=False)
                cur.execute(
                    """
                    MERGE dbo.ai_mv_query_cache AS target
                    USING (SELECT ? AS query_hash) AS src
                    ON (target.query_hash = src.query_hash)
                    WHEN MATCHED THEN
                        UPDATE SET result_json = ?, expires_at = DATEADD(MINUTE, 10, SYSUTCDATETIME()),
                                   last_hit_at = SYSUTCDATETIME()
                    WHEN NOT MATCHED THEN
                        INSERT (query_hash, normalized_query, tag_filter, result_json, expires_at)
                        VALUES (?, ?, ?, ?, DATEADD(MINUTE, 10, SYSUTCDATETIME()));
                    """,
                    q_hash,
                    items_json,
                    q_hash,
                    q_clean.lower(),
                    tag_clean,
                    items_json,
                )

            latency_ms = int((time.perf_counter() - t0) * 1000)
            if action_type == "rag_ask":
                summary = f"RAG 检索召回 {len(candidates)} 条候选，引用 Top {len(items)}"
            else:
                summary = f"混合检索召回 {len(candidates)} 条候选，返回 Top {len(items)}"
            _record_audit(
                cur,
                trace_id,
                action_type,
                "api",
                q_clean,
                model_name,
                [int(x["video_id"]) for x in items],
                False,
                latency_ms,
                summary,
                candidates_json=json.dumps([c["video_id"] for c in candidates[:30]]),
            )
            if latency_ms > 500:
                cur.execute(
                    """
                    INSERT INTO dbo.ai_optimization_experience
                        (category, pattern_key, observation_json, recommendation)
                    VALUES (N'slow_query', ?, ?,
                            N'建议检查 video_embedding 覆盖率或引入 HNSW/SQL Server 2025 原生向量索引。')
                    """,
                    q_clean[:180],
                    json.dumps({"latency_ms": latency_ms, "candidates": len(candidates)}, ensure_ascii=False),
                )
            conn.commit()
            return {
                "trace_id": trace_id,
                "query": q_clean,
                "tag": tag_clean,
                "limit": limit,
                "model": model_name,
                "cache_hit": False,
                "latency_ms": latency_ms,
                "items": items,
            }
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("AI 语义检索", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("AI 语义检索", exc) from exc


# ---------------------------------------------------------------------------
# 维度一：HTTP 路由
# ---------------------------------------------------------------------------
@router.get("/api/search/semantic", summary="SQL 词法 + 向量 + RRF 混合语义检索")
def semantic_search(
    q: str = Query(..., min_length=1, max_length=300),
    tag: Optional[str] = Query(default=None, max_length=50),
    limit: int = Query(default=10, ge=1, le=50),
    use_cache: bool = Query(default=True),
) -> Dict[str, Any]:
    return _run_semantic_search(q=q, tag=tag, limit=limit, use_cache=use_cache)


@router.post("/api/rag/ask", summary="抽取式 RAG 问答（返回片段摘录与视频引用）")
def rag_ask(req: RagAskRequest) -> Dict[str, Any]:
    srch = _run_semantic_search(
        q=req.question,
        tag=req.tag,
        limit=req.top_k,
        use_cache=False,
        action_type="rag_ask",
        include_snippets=True,
    )
    items = srch["items"]
    if not items:
        return {
            "trace_id": srch["trace_id"],
            "question": req.question,
            "answer": "当前视频库中没有找到语义相关的内容。",
            "citations": [],
            "model": srch.get("model"),
        }

    lines = ["根据视频库检索结果，以下是最相关的参考内容（抽取式摘要，未调用生成式大模型）："]
    citations: List[Dict[str, Any]] = []
    for idx, item in enumerate(items, 1):
        snippet = item.get("snippet") or item.get("description") or "暂无可用文本片段。"
        tags = item.get("tags") or "无"
        lines.append(f"{idx}. 《{item['title']}》（相关度 {item['score']}，标签：{tags}，{item['matched_reason']}）")
        lines.append(f"   摘要：{snippet}")
        lines.append(f"   出处：/player.html?id={item['video_id']}")
        citations.append(
            {
                "video_id": item["video_id"],
                "title": item["title"],
                "file_path": item["file_path"],
                "score": item["score"],
                "reason": item["matched_reason"],
                "tags": tags,
                "snippet": snippet,
                "url": f"/player.html?id={item['video_id']}",
            }
        )
    return {
        "trace_id": srch["trace_id"],
        "question": req.question,
        "answer": "\n".join(lines),
        "citations": citations,
        "model": srch.get("model"),
        "latency_ms": srch.get("latency_ms"),
    }


# ---------------------------------------------------------------------------
# 维度二：库内智能写入 & 任务队列
# ---------------------------------------------------------------------------
@router.post("/api/videos/ai", status_code=201, summary="写入视频（含字幕片段）并触发库内 AI 队列")
def create_video_ai(payload: VideoAICreate) -> Dict[str, Any]:
    tags_value = payload.tags or None
    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                uploader_id = _resolve_uploader(cur, payload.uploader_id)
                cur.execute(
                    "{CALL dbo.sp_add_video_ai (?, ?, ?, ?, ?, ?, ?)}",
                    payload.title,
                    payload.url,
                    uploader_id,
                    payload.description,
                    payload.duration,
                    tags_value,
                    payload.transcript,
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(status_code=500, detail="sp_add_video_ai 未返回新视频 ID。")
                video_id = int(row[0])
                queued_task_id = int(row[1]) if row[1] is not None else None
                _drain(cur)
                invalidate_search_cache(cur)
            conn.commit()

            worker_result = None
            if payload.run_worker_now:
                worker_result = process_pending_tasks(conn, limit=50)
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("新增 AI 视频", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("新增 AI 视频", exc) from exc

    return {
        "video_id": video_id,
        "queued_task_id": queued_task_id,
        "tags": tags_value,
        "uploader_id": uploader_id,
        "worker_result": worker_result,
    }


@router.post("/api/ai/worker/run", summary="运行 AI 任务队列 Worker")
def run_ai_worker(limit: int = Query(default=20, ge=1, le=200)) -> Dict[str, Any]:
    try:
        with _db_session() as conn:
            return process_pending_tasks(conn, limit=limit)
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("运行 AI Worker", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("运行 AI Worker", exc) from exc


@router.post("/api/ai/reindex", summary="为缺失向量（或指定模型）的视频重新排队")
def reindex_ai(
    force: bool = Query(default=False, description="true 时即使已有当前模型向量也重新排队"),
    include_chunks: bool = Query(default=True, description="同时为字幕片段向量重新排队"),
) -> Dict[str, Any]:
    provider = get_embedding_provider()
    model_name = provider.model_name
    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO dbo.ai_task_queue (video_id, task_type, priority, payload_json)
                    SELECT v.video_id, N'embed_video', 10, N'{"reason":"manual_reindex"}'
                    FROM dbo.video v
                    WHERE (
                            ? = 1
                            OR NOT EXISTS (
                                SELECT 1 FROM dbo.video_embedding e
                                WHERE e.video_id = v.video_id AND e.model_name = ?
                            )
                          )
                      AND NOT EXISTS (
                            SELECT 1 FROM dbo.ai_task_queue q
                            WHERE q.video_id = v.video_id
                              AND q.task_type = N'embed_video'
                              AND q.status IN (N'pending', N'running')
                          );
                    """,
                    1 if force else 0,
                    model_name,
                )
                enqueued_videos = max(0, int(cur.rowcount or 0))

                enqueued_chunks = 0
                if include_chunks:
                    cur.execute(
                        """
                        INSERT INTO dbo.ai_task_queue (video_id, task_type, priority, payload_json)
                        SELECT DISTINCT c.video_id, N'embed_chunks', 8, N'{"reason":"manual_reindex"}'
                        FROM dbo.video_chunk c
                        WHERE (
                                ? = 1
                                OR c.vector_json IS NULL
                                OR c.model_name <> ?
                              )
                          AND NOT EXISTS (
                                SELECT 1 FROM dbo.ai_task_queue q
                                WHERE q.video_id = c.video_id
                                  AND q.task_type = N'embed_chunks'
                                  AND q.status IN (N'pending', N'running')
                              );
                        """,
                        1 if force else 0,
                        model_name,
                    )
                    enqueued_chunks = max(0, int(cur.rowcount or 0))
            conn.commit()
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("AI 重新索引", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("AI 重新索引", exc) from exc

    return {
        "model": model_name,
        "force": force,
        "enqueued_videos": enqueued_videos,
        "enqueued_chunks": enqueued_chunks,
    }


@router.get("/api/ai/tasks", summary="查看 AI 任务队列")
def list_ai_tasks(limit: int = Query(default=30, ge=1, le=200)) -> Dict[str, Any]:
    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT TOP ({int(limit)}) task_id, video_id, task_type, status, priority, retry_count,
                           result_json, error_message, created_at, updated_at
                    FROM dbo.ai_task_queue
                    ORDER BY task_id DESC
                    """
                )
                items = [
                    {
                        "task_id": int(r[0]),
                        "video_id": int(r[1]),
                        "task_type": r[2],
                        "status": r[3],
                        "priority": int(r[4]),
                        "retry_count": int(r[5]),
                        "result": _json_loads_safe(r[6]),
                        "error_message": r[7],
                        "created_at": _fmt_dt(r[8]),
                        "updated_at": _fmt_dt(r[9]),
                    }
                    for r in cur.fetchall()
                ]
        return {"items": items, "total": len(items)}
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("查询 AI 任务", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("查询 AI 任务", exc) from exc


# ---------------------------------------------------------------------------
# 维度三：智能体版本化记忆
# ---------------------------------------------------------------------------
@router.post("/api/memories", status_code=201, summary="写入智能体记忆（自动版本化）")
def save_memory(payload: MemoryCreate) -> Dict[str, Any]:
    provider = get_embedding_provider()
    trace_id = f"mem-{uuid.uuid4().hex[:12]}"
    try:
        vec_json = json.dumps(provider.embed(payload.content))
        meta_json = json.dumps(payload.metadata, ensure_ascii=False) if payload.metadata else None

        with _db_session() as conn:
            with conn.cursor() as cur:
                if payload.owner_user_id is not None:
                    cur.execute("SELECT 1 FROM dbo.[user] WHERE user_id = ?", payload.owner_user_id)
                    if cur.fetchone() is None:
                        raise HTTPException(status_code=404, detail=f"用户不存在：user_id={payload.owner_user_id}")
                if payload.source_video_id is not None:
                    cur.execute("SELECT 1 FROM dbo.video WHERE video_id = ?", payload.source_video_id)
                    if cur.fetchone() is None:
                        raise HTTPException(status_code=404, detail=f"来源视频不存在：video_id={payload.source_video_id}")

                cur.execute(
                    "{CALL dbo.sp_save_agent_memory (?, ?, ?, ?, ?, ?, ?, ?)}",
                    payload.memory_key,
                    payload.scope,
                    payload.owner_user_id,
                    payload.memory_type,
                    payload.content,
                    meta_json,
                    vec_json,
                    payload.source_video_id,
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(status_code=500, detail="sp_save_agent_memory 未返回记忆版本信息。")
                memory_id, version = int(row[0]), int(row[1])
                parent_id = int(row[2]) if row[2] else None
                _drain(cur)
                _record_audit(
                    cur,
                    trace_id,
                    "memory_save",
                    "agent",
                    payload.memory_key,
                    provider.model_name,
                    [memory_id],
                    False,
                    0,
                    f"写入记忆版本 v{version}（parent={parent_id}）",
                )
            conn.commit()
        return {
            "memory_id": memory_id,
            "version": version,
            "parent_memory_id": parent_id,
            "trace_id": trace_id,
            "model": provider.model_name,
        }
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("保存智能体记忆", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("保存智能体记忆", exc) from exc


@router.get("/api/memories", summary="查询智能体记忆（可选历史版本）")
def list_memories(
    scope: Optional[str] = Query(default=None, max_length=20),
    memory_key: Optional[str] = Query(default=None, max_length=120),
    include_history: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=200),
) -> Dict[str, Any]:
    conds: List[str] = []
    params: List[Any] = []
    if not include_history:
        conds.append("is_active = 1")
    if scope and scope.strip():
        conds.append("scope = ?")
        params.append(scope.strip())
    if memory_key and memory_key.strip():
        conds.append("memory_key = ?")
        params.append(memory_key.strip())
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""

    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT TOP ({int(limit)}) memory_id, memory_key, scope, owner_user_id, memory_type,
                           content, source_video_id, version, is_active, parent_memory_id, created_at
                    FROM dbo.agent_memory
                    {where_sql}
                    ORDER BY updated_at DESC, version DESC
                    """,
                    *params,
                )
                items = [
                    {
                        "memory_id": int(r[0]),
                        "memory_key": r[1],
                        "scope": r[2],
                        "owner_user_id": r[3],
                        "memory_type": r[4],
                        "content": r[5],
                        "source_video_id": r[6],
                        "version": int(r[7]),
                        "is_active": bool(r[8]),
                        "parent_memory_id": r[9],
                        "created_at": _fmt_dt(r[10]),
                    }
                    for r in cur.fetchall()
                ]
        return {"items": items, "total": len(items)}
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("查询智能体记忆", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("查询智能体记忆", exc) from exc


@router.post("/api/memories/{memory_id}/rollback", summary="回滚到指定记忆版本（生成新的活跃版本）")
def rollback_memory(memory_id: int) -> Dict[str, Any]:
    provider = get_embedding_provider()
    trace_id = f"mrb-{uuid.uuid4().hex[:12]}"
    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT memory_key, scope, owner_user_id, memory_type, content, metadata_json,
                           vector_json, source_video_id, version
                    FROM dbo.agent_memory
                    WHERE memory_id = ?
                    """,
                    memory_id,
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="目标记忆版本不存在。")

                memory_key, scope, owner_id, memory_type, content, meta_json, vec_json, source_video_id = (
                    row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7]
                )
                source_version = int(row[8])
                if not vec_json:
                    vec_json = json.dumps(provider.embed(content or ""))

                cur.execute(
                    "{CALL dbo.sp_save_agent_memory (?, ?, ?, ?, ?, ?, ?, ?)}",
                    memory_key,
                    scope,
                    owner_id,
                    memory_type,
                    content,
                    meta_json,
                    vec_json,
                    source_video_id,
                )
                new_row = cur.fetchone()
                if new_row is None:
                    raise HTTPException(status_code=500, detail="sp_save_agent_memory 未返回新的记忆版本。")
                new_memory_id, new_version = int(new_row[0]), int(new_row[1])
                _drain(cur)
                _record_audit(
                    cur,
                    trace_id,
                    "memory_rollback",
                    "agent",
                    memory_key,
                    provider.model_name,
                    [new_memory_id],
                    False,
                    0,
                    f"从 memory_id={memory_id}（v{source_version}）回滚生成 v{new_version}",
                )
            conn.commit()
        return {
            "rolled_back_from": memory_id,
            "new_memory_id": new_memory_id,
            "new_version": new_version,
            "trace_id": trace_id,
        }
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("回滚智能体记忆", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("回滚智能体记忆", exc) from exc


# ---------------------------------------------------------------------------
# 维度四：自治与可观测
# ---------------------------------------------------------------------------
@router.get("/api/observability/dashboard", summary="AI 可观测指标总览")
def observability_dashboard() -> Dict[str, Any]:
    provider = get_embedding_provider()
    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM dbo.v_ai_observability_dashboard")
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(status_code=500, detail="可观测视图未返回数据。")
                cols = [d[0] for d in cur.description]
                summary = {col: _json_number(val) for col, val in zip(cols, row)}

                cur.execute(
                    """
                    SELECT TOP 10 exp_id, category, pattern_key, recommendation, status, created_at
                    FROM dbo.ai_optimization_experience
                    WHERE status = N'open'
                    ORDER BY exp_id DESC
                    """
                )
                tips = [
                    {
                        "exp_id": int(r[0]),
                        "category": r[1],
                        "pattern_key": r[2],
                        "recommendation": r[3],
                        "status": r[4],
                        "created_at": _fmt_dt(r[5]),
                    }
                    for r in cur.fetchall()
                ]
        return {"summary": summary, "optimization_tips": tips, "model": provider.model_name}
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("查询 AI 可观测指标", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("查询 AI 可观测指标", exc) from exc


@router.get("/api/observability/audits", summary="最近 AI 审计日志")
def list_audits(limit: int = Query(default=30, ge=1, le=200)) -> Dict[str, Any]:
    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT TOP ({int(limit)}) audit_id, trace_id, action_type, actor_type, query_text,
                           model_name, cache_hit, latency_ms, reasoning_summary,
                           user_feedback_score, feedback_comment, created_at
                    FROM dbo.ai_audit_log
                    ORDER BY audit_id DESC
                    """
                )
                items = [
                    {
                        "audit_id": int(r[0]),
                        "trace_id": r[1],
                        "action_type": r[2],
                        "actor_type": r[3],
                        "query_text": r[4],
                        "model_name": r[5],
                        "cache_hit": bool(r[6]),
                        "latency_ms": int(r[7]),
                        "reasoning_summary": r[8],
                        "user_feedback_score": r[9],
                        "feedback_comment": r[10],
                        "created_at": _fmt_dt(r[11]),
                    }
                    for r in cur.fetchall()
                ]
        return {"items": items, "total": len(items)}
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("查询 AI 审计日志", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("查询 AI 审计日志", exc) from exc


@router.post("/api/observability/feedback", summary="提交语义检索 / RAG 结果评分")
def submit_feedback(payload: FeedbackRequest) -> Dict[str, Any]:
    try:
        with _db_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE dbo.ai_audit_log
                    SET user_feedback_score = ?, feedback_comment = ?
                    WHERE trace_id = ?
                      AND action_type IN (N'semantic_search', N'rag_ask')
                    """,
                    payload.score,
                    payload.comment,
                    payload.trace_id,
                )
                if cur.rowcount == 0:
                    raise HTTPException(status_code=404, detail="未找到对应的语义检索 / RAG 审计记录。")

                if payload.score <= 2:
                    cur.execute(
                        """
                        INSERT INTO dbo.ai_optimization_experience
                            (category, pattern_key, observation_json, recommendation)
                        VALUES (N'low_feedback', ?, ?,
                                N'检测到低分搜索反馈，建议补充视频描述/字幕片段或调整 Embedding 模型。')
                        """,
                        payload.trace_id,
                        json.dumps(
                            {"score": payload.score, "comment": payload.comment},
                            ensure_ascii=False,
                        ),
                    )
            conn.commit()
        return {"status": "recorded", "trace_id": payload.trace_id, "score": payload.score}
    except HTTPException:
        raise
    except PyODBCError as exc:
        raise _ai_db_error("提交 AI 反馈", exc) from exc
    except Exception as exc:
        raise _internal_ai_error("提交 AI 反馈", exc) from exc
