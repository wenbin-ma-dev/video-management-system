# -*- coding: utf-8 -*-
"""
in_db_worker.py — AI 任务队列工作器
===================================

当视频写入/更新 dbo.video 时，数据库触发器 dbo.tr_video_ai_enqueue 会在同一事务内
向 dbo.ai_task_queue 自动投递 embed_video / auto_tag 任务；通过 sp_add_video_ai
写入字幕时还会投递 embed_chunks 任务。本模块消费队列并把计算结果（向量、自动标签、
多模态摘要资产）回写库内，同时将每次执行记录到 dbo.ai_audit_log。

可靠性优化：
  * 使用 UPDATE ... OUTPUT + UPDLOCK/READPAST 原子认领任务，避免多个 Worker 重复消费；
  * 自动恢复超过阈值仍处于 running 的僵死任务（AI_TASK_STALE_MINUTES，默认 30 分钟）；
  * 单个任务失败只回滚该任务自己的事务，并记录失败状态、重试次数与审计日志。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Dict, List, Optional

from ai_engine import content_hash, get_embedding_provider, suggest_auto_tags


def _stale_minutes() -> int:
    try:
        value = int(os.getenv("AI_TASK_STALE_MINUTES", "30"))
    except ValueError:
        value = 30
    return max(0, min(value, 24 * 60))


def _claim_tasks(conn: Any, limit: int) -> List[Any]:
    """原子地把最多 limit 条 pending 任务改为 running 并返回。"""
    cursor = conn.cursor()
    cursor.execute(
        f"""
        ;WITH picked AS (
            SELECT TOP ({int(limit)}) task_id
            FROM dbo.ai_task_queue WITH (UPDLOCK, READPAST, ROWLOCK)
            WHERE status = N'pending'
            ORDER BY priority DESC, created_at ASC, task_id ASC
        )
        UPDATE q
        SET status = N'running', updated_at = SYSUTCDATETIME()
        OUTPUT inserted.task_id, inserted.video_id, inserted.task_type, inserted.payload_json
        FROM dbo.ai_task_queue q
        JOIN picked p ON p.task_id = q.task_id;
        """
    )
    tasks = cursor.fetchall()
    conn.commit()
    return list(tasks)


def process_pending_tasks(conn: Any, limit: int = 20, recover_stale: bool = True) -> Dict[str, Any]:
    """
    消费 dbo.ai_task_queue 中的 pending 任务。
    返回执行统计：claimed / processed / succeeded / failed / recovered_stale / details。
    """
    limit = max(1, min(int(limit), 500))
    provider = get_embedding_provider()
    cursor = conn.cursor()

    stats: Dict[str, Any] = {
        "model": provider.model_name,
        "claimed": 0,
        "processed": 0,
        "succeeded": 0,
        "failed": 0,
        "recovered_stale": 0,
        "details": [],
    }

    # 恢复卡死在 running 状态的历史任务（例如 Worker 进程被强制结束）
    stale_minutes = _stale_minutes() if recover_stale else 0
    if stale_minutes > 0:
        cursor.execute(
            """
            UPDATE dbo.ai_task_queue
            SET status = N'pending',
                error_message = N'stale running task recovered',
                updated_at = SYSUTCDATETIME()
            WHERE status = N'running'
              AND updated_at < DATEADD(MINUTE, ?, SYSUTCDATETIME())
            """,
            -stale_minutes,
        )
        stats["recovered_stale"] = max(0, int(cursor.rowcount or 0))
        conn.commit()

    tasks = _claim_tasks(conn, limit)
    stats["claimed"] = len(tasks)

    for task_id, video_id, task_type, _payload in tasks:
        t0 = time.perf_counter()
        trace_id = f"wrk-{uuid.uuid4().hex[:12]}"
        stats["processed"] += 1

        try:
            result: Dict[str, Any] = {}
            if task_type == "embed_video":
                result = _handle_embed_video(cursor, provider, int(video_id))
            elif task_type == "auto_tag":
                result = _handle_auto_tag(cursor, int(video_id))
            elif task_type == "embed_chunks":
                result = _handle_embed_chunks(cursor, provider, int(video_id))
            else:
                result = {"skipped": True, "reason": f"unknown task_type={task_type}"}

            latency_ms = int((time.perf_counter() - t0) * 1000)
            # 向量 / 自动标签 / 字幕片段回写后清空语义检索缓存，避免返回旧排序
            cursor.execute("DELETE FROM dbo.ai_mv_query_cache")
            cursor.execute(
                """
                UPDATE dbo.ai_task_queue
                SET status = N'succeeded', result_json = ?, error_message = NULL,
                    updated_at = SYSUTCDATETIME()
                WHERE task_id = ?
                """,
                json.dumps(result, ensure_ascii=False),
                task_id,
            )
            cursor.execute(
                """
                INSERT INTO dbo.ai_audit_log
                    (trace_id, action_type, actor_type, query_text, model_name,
                     selected_ids_json, latency_ms, reasoning_summary)
                VALUES (?, ?, N'worker', ?, ?, ?, ?, ?)
                """,
                trace_id,
                f"in_db_{task_type}",
                f"video_id={video_id}",
                provider.model_name,
                json.dumps([int(video_id)]),
                latency_ms,
                json.dumps(result, ensure_ascii=False),
            )
            conn.commit()
            stats["succeeded"] += 1
            stats["details"].append(
                {
                    "task_id": int(task_id),
                    "video_id": int(video_id),
                    "task_type": str(task_type),
                    "status": "succeeded",
                }
            )
        except Exception as exc:
            conn.rollback()
            latency_ms = int((time.perf_counter() - t0) * 1000)
            err = str(exc)[:900]
            try:
                cursor.execute(
                    """
                    UPDATE dbo.ai_task_queue
                    SET status = N'failed', retry_count = retry_count + 1,
                        error_message = ?, updated_at = SYSUTCDATETIME()
                    WHERE task_id = ?
                    """,
                    err,
                    task_id,
                )
                cursor.execute(
                    """
                    INSERT INTO dbo.ai_audit_log
                        (trace_id, action_type, actor_type, query_text, model_name,
                         latency_ms, reasoning_summary)
                    VALUES (?, ?, N'worker', ?, ?, ?, ?)
                    """,
                    trace_id,
                    f"in_db_{task_type}_failed",
                    f"video_id={video_id}",
                    provider.model_name,
                    latency_ms,
                    err,
                )
                conn.commit()
            except Exception as persist_exc:  # 持久化失败信息本身也可能失败
                conn.rollback()
                err = f"{err} | persist failure: {persist_exc}"[:900]
            stats["failed"] += 1
            stats["details"].append(
                {
                    "task_id": int(task_id),
                    "video_id": int(video_id),
                    "task_type": str(task_type),
                    "status": "failed",
                    "error": err,
                }
            )

    return stats


def _handle_embed_video(cursor: Any, provider: Any, video_id: int) -> Dict[str, Any]:
    cursor.execute(
        """
        SELECT v.title, ISNULL(v.description, N''),
               STUFF((
                   SELECT N',' + t.tag_name
                   FROM dbo.video_tag vt
                   JOIN dbo.tag t ON vt.tag_id = t.tag_id
                   WHERE vt.video_id = v.video_id
                   FOR XML PATH(''), TYPE
               ).value('.', 'NVARCHAR(MAX)'), 1, 1, N'') AS tags
        FROM dbo.video v
        WHERE v.video_id = ?
        """,
        video_id,
    )
    row = cursor.fetchone()
    if not row:
        raise ValueError(f"video_id={video_id} 不存在")

    title, description, tags = row[0] or "", row[1] or "", row[2] or ""
    snapshot = f"标题: {title}\n标签: {tags}\n简介: {description}"
    c_hash = content_hash(snapshot)
    vec = provider.embed(snapshot)
    vec_json = json.dumps(vec)
    dim = len(vec)

    cursor.execute(
        """
        UPDATE dbo.video_embedding
        SET dimension = ?, vector_json = ?, content_hash = ?, text_snapshot = ?,
            updated_at = SYSUTCDATETIME()
        WHERE video_id = ? AND model_name = ?
        """,
        dim,
        vec_json,
        c_hash,
        snapshot,
        video_id,
        provider.model_name,
    )
    if cursor.rowcount == 0:
        cursor.execute(
            """
            INSERT INTO dbo.video_embedding
                (video_id, model_name, dimension, vector_json, content_hash, text_snapshot)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            video_id,
            provider.model_name,
            dim,
            vec_json,
            c_hash,
            snapshot,
        )
    return {
        "embedded": True,
        "dimension": dim,
        "model": provider.model_name,
        "content_hash": c_hash[:12],
    }


def _handle_auto_tag(cursor: Any, video_id: int) -> Dict[str, Any]:
    cursor.execute(
        "SELECT title, ISNULL(description, N'') FROM dbo.video WHERE video_id = ?",
        video_id,
    )
    row = cursor.fetchone()
    if not row:
        raise ValueError(f"video_id={video_id} 不存在")

    suggested = suggest_auto_tags(row[0] or "", row[1] or "")
    added: List[str] = []
    for tag_name in suggested:
        cursor.execute("SELECT tag_id FROM dbo.tag WHERE tag_name = ?", tag_name)
        t_row = cursor.fetchone()
        if t_row:
            tag_id = int(t_row[0])
        else:
            cursor.execute(
                "INSERT INTO dbo.tag (tag_name) OUTPUT INSERTED.tag_id VALUES (?)",
                tag_name,
            )
            tag_id = int(cursor.fetchone()[0])

        cursor.execute(
            "SELECT 1 FROM dbo.video_tag WHERE video_id = ? AND tag_id = ?",
            video_id,
            tag_id,
        )
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT INTO dbo.video_tag (video_id, tag_id) VALUES (?, ?)",
                video_id,
                tag_id,
            )
            added.append(tag_name)

    if suggested:
        cursor.execute(
            """
            INSERT INTO dbo.video_multimodal_asset
                (video_id, asset_type, content_text, metadata_json)
            VALUES (?, N'auto_tags', ?, ?)
            """,
            video_id,
            ",".join(suggested),
            json.dumps(
                {
                    "suggested_tags": suggested,
                    "added_tags": added,
                    "source": "in_db_auto_tag",
                },
                ensure_ascii=False,
            ),
        )
    return {"auto_tags": suggested, "added_tags": added}


def _handle_embed_chunks(cursor: Any, provider: Any, video_id: int) -> Dict[str, Any]:
    cursor.execute(
        "SELECT chunk_id, chunk_text FROM dbo.video_chunk WHERE video_id = ? ORDER BY chunk_index ASC",
        video_id,
    )
    rows = cursor.fetchall()
    updated = 0
    for chunk_id, chunk_text in rows:
        vec = provider.embed(chunk_text or "")
        cursor.execute(
            "UPDATE dbo.video_chunk SET model_name = ?, vector_json = ? WHERE chunk_id = ?",
            provider.model_name,
            json.dumps(vec),
            chunk_id,
        )
        updated += 1
    return {"chunks_embedded": updated, "model": provider.model_name}


if __name__ == "__main__":
    # 可作为批处理/守护脚本运行（复用项目根目录 database.py 的 open_connection）
    from database import open_connection

    conn = open_connection()
    try:
        res = process_pending_tasks(conn, limit=50)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        conn.close()
