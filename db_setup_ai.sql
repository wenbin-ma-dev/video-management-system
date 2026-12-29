/* ============================================================================
   db_setup_ai.sql
   基于 wenbin-ma-dev/video-management-system 的四维度 AI 原生数据库升级脚本
   兼容环境: Microsoft SQL Server 2008+ (已在 2019 Express 实测；未使用 THROW/STRING_SPLIT 等新语法)
   设计原则: 100% 幂等、可重复执行、不破坏原有四表与 sp_add_video_web
   ============================================================================ */

IF DB_ID(N'video_mgmt') IS NULL
BEGIN
    CREATE DATABASE [video_mgmt];
END
GO

USE [video_mgmt];
GO

SET NOCOUNT ON;
GO

/* ============================================================================
   基础保护: 若原库尚未初始化四表，请先执行原仓库的 db_setup.sql
   ============================================================================ */
IF OBJECT_ID(N'dbo.video', N'U') IS NULL
BEGIN
    RAISERROR(N'未检测到基础表 dbo.video，请先执行原仓库 db_setup.sql 初始化基础结构。', 16, 1);
    RETURN;
END
GO

/* ============================================================================
   维度一：关系模型 → AI 语义检索
   - video_embedding: 视频级向量存储（兼容 JSON 数组，附 SQL Server 2025 VECTOR 迁移说明）
   - video_chunk: 视频时间片段与字幕/转录向量（支撑片段级 RAG 检索）
   ============================================================================ */
IF OBJECT_ID(N'dbo.video_embedding', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.video_embedding (
        embedding_id    INT IDENTITY(1,1) PRIMARY KEY,
        video_id        INT NOT NULL,
        model_name      NVARCHAR(100) NOT NULL DEFAULT N'local-semantic-v1',
        dimension       INT NOT NULL DEFAULT 128 CHECK (dimension > 0),
        -- 说明: SQL Server 2025 可升级为 VECTOR(1536)；此处用 NVARCHAR(MAX) 存放 JSON 浮点数组以兼容 2016-2022
        vector_json     NVARCHAR(MAX) NOT NULL,
        content_hash    CHAR(64) NOT NULL,
        text_snapshot   NVARCHAR(MAX) NULL,
        updated_at      DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        CONSTRAINT FK_video_embedding_video
            FOREIGN KEY (video_id) REFERENCES dbo.video(video_id) ON DELETE CASCADE,
        CONSTRAINT UQ_video_embedding_model
            UNIQUE (video_id, model_name)
    );
END
GO

IF OBJECT_ID(N'dbo.video_chunk', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.video_chunk (
        chunk_id            INT IDENTITY(1,1) PRIMARY KEY,
        video_id            INT NOT NULL,
        chunk_index         INT NOT NULL CHECK (chunk_index >= 0),
        start_sec           INT NOT NULL DEFAULT 0 CHECK (start_sec >= 0),
        end_sec             INT NOT NULL DEFAULT 0 CHECK (end_sec >= 0),
        chunk_text          NVARCHAR(MAX) NOT NULL,
        model_name          NVARCHAR(100) NOT NULL DEFAULT N'local-semantic-v1',
        vector_json         NVARCHAR(MAX) NULL,
        created_at          DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        CONSTRAINT FK_video_chunk_video
            FOREIGN KEY (video_id) REFERENCES dbo.video(video_id) ON DELETE CASCADE,
        CONSTRAINT UQ_video_chunk_order
            UNIQUE (video_id, chunk_index)
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_video_embedding_video' AND object_id = OBJECT_ID(N'dbo.video_embedding'))
    CREATE INDEX idx_video_embedding_video ON dbo.video_embedding(video_id, model_name);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_video_chunk_video' AND object_id = OBJECT_ID(N'dbo.video_chunk'))
    CREATE INDEX idx_video_chunk_video ON dbo.video_chunk(video_id, start_sec);
GO

/* ============================================================================
   维度二：传统计算 → 库内智能（AIDB 理念：数据/模型/任务/工具在库内统一纳管）
   - ai_model_registry: 模型注册表（纳管向量模型、重排模型、多模态模型元信息）
   - ai_task_queue: 库内 AI 任务队列（写入视频后由触发器自动入队）
   - tr_video_ai_enqueue: 事务内自动触发向量化/自动标签任务
   - sp_add_video_ai: 升级版写入存储过程（兼容原有参数 + 多模态元数据/片段）
   ============================================================================ */
IF OBJECT_ID(N'dbo.ai_model_registry', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.ai_model_registry (
        model_id        INT IDENTITY(1,1) PRIMARY KEY,
        model_name      NVARCHAR(100) NOT NULL UNIQUE,
        model_type      NVARCHAR(30) NOT NULL CHECK (model_type IN (N'embedding', N'rerank', N'llm', N'multimodal')),
        provider        NVARCHAR(50) NOT NULL,
        dimension       INT NULL,
        endpoint_hint   NVARCHAR(300) NULL,
        is_active       BIT NOT NULL DEFAULT 1,
        created_at      DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM dbo.ai_model_registry WHERE model_name = N'local-semantic-v1')
BEGIN
    INSERT INTO dbo.ai_model_registry (model_name, model_type, provider, dimension, endpoint_hint, is_active)
    VALUES (N'local-semantic-v1', N'embedding', N'builtin-python', 128, N'local://ngram-synonym-v1', 1);
END
GO

IF OBJECT_ID(N'dbo.ai_task_queue', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.ai_task_queue (
        task_id         BIGINT IDENTITY(1,1) PRIMARY KEY,
        video_id        INT NOT NULL,
        task_type       NVARCHAR(40) NOT NULL CHECK (task_type IN (N'embed_video', N'auto_tag', N'summarize', N'embed_chunks')),
        status          NVARCHAR(20) NOT NULL DEFAULT N'pending' CHECK (status IN (N'pending', N'running', N'succeeded', N'failed')),
        priority        INT NOT NULL DEFAULT 5,
        payload_json    NVARCHAR(MAX) NULL,
        result_json     NVARCHAR(MAX) NULL,
        error_message   NVARCHAR(1000) NULL,
        retry_count     INT NOT NULL DEFAULT 0,
        created_at      DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        updated_at      DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        CONSTRAINT FK_ai_task_queue_video
            FOREIGN KEY (video_id) REFERENCES dbo.video(video_id) ON DELETE CASCADE
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_ai_task_queue_status' AND object_id = OBJECT_ID(N'dbo.ai_task_queue'))
    CREATE INDEX idx_ai_task_queue_status ON dbo.ai_task_queue(status, priority DESC, created_at ASC);
GO

/* 触发器: 视频新增或标题/简介变更时，自动向库内任务队列投递向量化与自动标签任务 */
IF OBJECT_ID(N'dbo.tr_video_ai_enqueue', N'TR') IS NOT NULL
    DROP TRIGGER dbo.tr_video_ai_enqueue;
GO

CREATE TRIGGER dbo.tr_video_ai_enqueue
ON dbo.video
AFTER INSERT, UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    -- 仅在新增，或标题/简介实际发生变化时触发
    INSERT INTO dbo.ai_task_queue (video_id, task_type, priority, payload_json)
    SELECT
        i.video_id,
        N'embed_video',
        10,
        N'{"reason":"db_trigger","fields":["title","description"]}'
    FROM inserted i
    LEFT JOIN deleted d ON i.video_id = d.video_id
    WHERE d.video_id IS NULL
       OR ISNULL(i.title, N'') <> ISNULL(d.title, N'')
       OR ISNULL(i.description, N'') <> ISNULL(d.description, N'');

    -- 新增视频时同时触发库内智能自动标签建议任务
    INSERT INTO dbo.ai_task_queue (video_id, task_type, priority, payload_json)
    SELECT
        i.video_id,
        N'auto_tag',
        5,
        N'{"reason":"db_trigger_insert"}'
    FROM inserted i
    LEFT JOIN deleted d ON i.video_id = d.video_id
    WHERE d.video_id IS NULL;
END
GO

/* 升级版存储过程: 复用原有 sp_add_video_web，并记录可选的初始片段/元数据 */
IF OBJECT_ID(N'dbo.sp_add_video_ai', N'P') IS NOT NULL
    DROP PROCEDURE dbo.sp_add_video_ai;
GO

CREATE PROCEDURE dbo.sp_add_video_ai
    @title          NVARCHAR(200),
    @file_path      NVARCHAR(500),
    @uploader_id    INT,
    @description    NVARCHAR(MAX) = N'',
    @duration       INT = 0,
    @tags           NVARCHAR(4000) = N'',
    @transcript     NVARCHAR(MAX) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @tmp TABLE (video_id INT);
    DECLARE @new_video_id INT;
    DECLARE @queued_task_id BIGINT;

    BEGIN TRANSACTION;
    BEGIN TRY
        -- 调用原有规范的多标签写入存储过程
        INSERT INTO @tmp (video_id)
        EXEC dbo.sp_add_video_web
            @title = @title,
            @file_path = @file_path,
            @description = @description,
            @duration = @duration,
            @uploader_id = @uploader_id,
            @tags = @tags;

        SELECT TOP 1 @new_video_id = video_id FROM @tmp;

        -- 若提供了字幕/转录文本，写入片段表并入队片段向量化任务
        IF @transcript IS NOT NULL AND LEN(LTRIM(RTRIM(@transcript))) > 0
        BEGIN
            INSERT INTO dbo.video_chunk (video_id, chunk_index, start_sec, end_sec, chunk_text)
            VALUES (@new_video_id, 0, 0, ISNULL(@duration, 0), @transcript);

            INSERT INTO dbo.ai_task_queue (video_id, task_type, priority, payload_json)
            VALUES (@new_video_id, N'embed_chunks', 8, N'{"source":"sp_add_video_ai"}');
        END

        SELECT TOP 1 @queued_task_id = task_id
        FROM dbo.ai_task_queue
        WHERE video_id = @new_video_id AND task_type = N'embed_video'
        ORDER BY task_id DESC;

        COMMIT TRANSACTION;

        SELECT @new_video_id AS video_id, @queued_task_id AS queued_task_id;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
        DECLARE @err_msg_add NVARCHAR(4000);
        SET @err_msg_add = ERROR_MESSAGE();
        RAISERROR(N'%s', 16, 1, @err_msg_add);
    END CATCH
END
GO

/* ============================================================================
   维度三：事务与持久化 → 智能体记忆
   - video_multimodal_asset: 多模态与半结构化资产（关键帧描述、OCR、摘要、音频转录）
   - agent_memory: 智能体长期/共享/可追溯/版本化记忆
   - sp_save_agent_memory: 支持版本链与软替代的记忆写入存储过程
   ============================================================================ */
IF OBJECT_ID(N'dbo.video_multimodal_asset', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.video_multimodal_asset (
        asset_id        BIGINT IDENTITY(1,1) PRIMARY KEY,
        video_id        INT NOT NULL,
        asset_type      NVARCHAR(30) NOT NULL CHECK (asset_type IN (N'keyframe', N'audio_transcript', N'ocr', N'summary', N'auto_tags')),
        timestamp_sec   INT NULL CHECK (timestamp_sec IS NULL OR timestamp_sec >= 0),
        content_text    NVARCHAR(MAX) NULL,
        metadata_json   NVARCHAR(MAX) NULL,
        vector_json     NVARCHAR(MAX) NULL,
        created_at      DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        CONSTRAINT FK_video_multimodal_video
            FOREIGN KEY (video_id) REFERENCES dbo.video(video_id) ON DELETE CASCADE
    );
END
GO

IF OBJECT_ID(N'dbo.agent_memory', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.agent_memory (
        memory_id           BIGINT IDENTITY(1,1) PRIMARY KEY,
        memory_key          NVARCHAR(120) NOT NULL,          -- 语义逻辑键，同一键可形成版本链
        scope               NVARCHAR(20) NOT NULL DEFAULT N'shared' CHECK (scope IN (N'user', N'shared', N'system')),
        owner_user_id       INT NULL,
        memory_type         NVARCHAR(30) NOT NULL DEFAULT N'fact' CHECK (memory_type IN (N'preference', N'fact', N'episode', N'clip_recipe')),
        content             NVARCHAR(MAX) NOT NULL,
        metadata_json       NVARCHAR(MAX) NULL,
        vector_json         NVARCHAR(MAX) NULL,
        source_video_id     INT NULL,
        version             INT NOT NULL DEFAULT 1,
        is_active           BIT NOT NULL DEFAULT 1,
        parent_memory_id    BIGINT NULL,
        created_at          DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        updated_at          DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        -- 注意：SQL Server 不允许同时存在多条 SET NULL/CASCADE 路径指向同一张表，
        -- 因此 owner_user_id 使用 NO ACTION（默认），source_video_id 使用 SET NULL，
        -- 保证删除视频时能正常级联且不会阻止视频删除。
        CONSTRAINT FK_agent_memory_user
            FOREIGN KEY (owner_user_id) REFERENCES dbo.[user](user_id),
        CONSTRAINT FK_agent_memory_video
            FOREIGN KEY (source_video_id) REFERENCES dbo.video(video_id) ON DELETE SET NULL
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_agent_memory_key_active' AND object_id = OBJECT_ID(N'dbo.agent_memory'))
    CREATE INDEX idx_agent_memory_key_active ON dbo.agent_memory(memory_key, scope, is_active, version DESC);
GO

/* 版本化记忆写入存储过程: 自动递增版本号、停用旧版本、保留完整可追溯链条 */
IF OBJECT_ID(N'dbo.sp_save_agent_memory', N'P') IS NOT NULL
    DROP PROCEDURE dbo.sp_save_agent_memory;
GO

CREATE PROCEDURE dbo.sp_save_agent_memory
    @memory_key         NVARCHAR(120),
    @scope              NVARCHAR(20) = N'shared',
    @owner_user_id      INT = NULL,
    @memory_type        NVARCHAR(30) = N'fact',
    @content            NVARCHAR(MAX),
    @metadata_json      NVARCHAR(MAX) = NULL,
    @vector_json        NVARCHAR(MAX) = NULL,
    @source_video_id    INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @prev_id BIGINT = NULL;
    DECLARE @next_ver INT = 1;
    DECLARE @new_id BIGINT;

    BEGIN TRANSACTION;
    BEGIN TRY
        SELECT TOP 1
            @prev_id = memory_id,
            @next_ver = version + 1
        FROM dbo.agent_memory WITH (UPDLOCK, HOLDLOCK)
        WHERE memory_key = @memory_key
          AND scope = @scope
          AND ISNULL(owner_user_id, -1) = ISNULL(@owner_user_id, -1)
        ORDER BY version DESC;

        IF @prev_id IS NOT NULL
        BEGIN
            UPDATE dbo.agent_memory
            SET is_active = 0, updated_at = SYSUTCDATETIME()
            WHERE memory_key = @memory_key
              AND scope = @scope
              AND ISNULL(owner_user_id, -1) = ISNULL(@owner_user_id, -1)
              AND is_active = 1;
        END

        INSERT INTO dbo.agent_memory (
            memory_key, scope, owner_user_id, memory_type, content,
            metadata_json, vector_json, source_video_id, version, is_active, parent_memory_id
        )
        VALUES (
            @memory_key, @scope, @owner_user_id, @memory_type, @content,
            @metadata_json, @vector_json, @source_video_id, @next_ver, 1, @prev_id
        );

        SET @new_id = SCOPE_IDENTITY();
        COMMIT TRANSACTION;

        SELECT @new_id AS memory_id, @next_ver AS version, @prev_id AS parent_memory_id;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
        DECLARE @err_msg_mem NVARCHAR(4000);
        SET @err_msg_mem = ERROR_MESSAGE();
        RAISERROR(N'%s', 16, 1, @err_msg_mem);
    END CATCH
END
GO

/* ============================================================================
   维度四：传统运维 → 自治与可观测
   - ai_audit_log: AI 决策审计与全链路追踪表
   - ai_mv_query_cache: 语义查询主动物化视图缓存表
   - ai_optimization_experience: 自治调优经验库
   - v_video_ai_catalog / v_ai_observability_dashboard: 可观测指标视图
   ============================================================================ */
IF OBJECT_ID(N'dbo.ai_audit_log', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.ai_audit_log (
        audit_id            BIGINT IDENTITY(1,1) PRIMARY KEY,
        trace_id            NVARCHAR(64) NOT NULL,
        action_type         NVARCHAR(40) NOT NULL, -- semantic_search, rag_ask, in_db_embed, auto_tag, memory_save, memory_rollback
        actor_type          NVARCHAR(30) NOT NULL DEFAULT N'api', -- api, worker, agent, db_trigger
        query_text          NVARCHAR(MAX) NULL,
        model_name          NVARCHAR(100) NULL,
        candidates_json     NVARCHAR(MAX) NULL,
        selected_ids_json   NVARCHAR(MAX) NULL,
        cache_hit           BIT NOT NULL DEFAULT 0,
        latency_ms          INT NOT NULL DEFAULT 0,
        reasoning_summary   NVARCHAR(MAX) NULL,
        user_feedback_score INT NULL CHECK (user_feedback_score IS NULL OR (user_feedback_score BETWEEN 1 AND 5)),
        feedback_comment    NVARCHAR(500) NULL,
        created_at          DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_ai_audit_trace' AND object_id = OBJECT_ID(N'dbo.ai_audit_log'))
    CREATE INDEX idx_ai_audit_trace ON dbo.ai_audit_log(trace_id);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'idx_ai_audit_created' AND object_id = OBJECT_ID(N'dbo.ai_audit_log'))
    CREATE INDEX idx_ai_audit_created ON dbo.ai_audit_log(created_at DESC, action_type);
GO

IF OBJECT_ID(N'dbo.ai_mv_query_cache', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.ai_mv_query_cache (
        cache_id            BIGINT IDENTITY(1,1) PRIMARY KEY,
        query_hash          CHAR(64) NOT NULL UNIQUE,
        normalized_query    NVARCHAR(500) NOT NULL,
        tag_filter          NVARCHAR(100) NULL,
        result_json         NVARCHAR(MAX) NOT NULL,
        hit_count           INT NOT NULL DEFAULT 0,
        last_hit_at         DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
        expires_at          DATETIME2 NOT NULL,
        created_at          DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'dbo.ai_optimization_experience', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.ai_optimization_experience (
        exp_id              BIGINT IDENTITY(1,1) PRIMARY KEY,
        category            NVARCHAR(40) NOT NULL, -- slow_query, low_feedback, cache_hotspot, index_advice
        pattern_key         NVARCHAR(200) NOT NULL,
        observation_json    NVARCHAR(MAX) NULL,
        recommendation      NVARCHAR(1000) NOT NULL,
        status              NVARCHAR(20) NOT NULL DEFAULT N'open' CHECK (status IN (N'open', N'applied', N'dismissed')),
        created_at          DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
    );
END
GO

/* 视频 AI 全景视图: 兼容原 v_video_detail 字段并附加向量/片段/多模态资产覆盖率 */
IF OBJECT_ID(N'dbo.v_video_ai_catalog', N'V') IS NOT NULL
    DROP VIEW dbo.v_video_ai_catalog;
GO

CREATE VIEW dbo.v_video_ai_catalog
AS
SELECT
    v.video_id,
    v.title,
    v.description,
    v.file_path,
    v.duration,
    v.uploader_id,
    v.upload_time,
    CASE WHEN EXISTS (SELECT 1 FROM dbo.video_embedding e WHERE e.video_id = v.video_id) THEN 1 ELSE 0 END AS has_embedding,
    (SELECT COUNT(1) FROM dbo.video_chunk c WHERE c.video_id = v.video_id) AS chunk_count,
    (SELECT COUNT(1) FROM dbo.video_multimodal_asset m WHERE m.video_id = v.video_id) AS multimodal_count,
    (SELECT COUNT(1) FROM dbo.ai_task_queue q WHERE q.video_id = v.video_id AND q.status = N'pending') AS pending_ai_tasks
FROM dbo.video v;
GO

/* 自治可观测总览视图 */
IF OBJECT_ID(N'dbo.v_ai_observability_dashboard', N'V') IS NOT NULL
    DROP VIEW dbo.v_ai_observability_dashboard;
GO

CREATE VIEW dbo.v_ai_observability_dashboard
AS
SELECT
    (SELECT COUNT(1) FROM dbo.video) AS total_videos,
    (SELECT COUNT(DISTINCT video_id) FROM dbo.video_embedding) AS embedded_videos,
    (SELECT COUNT(1) FROM dbo.video_chunk) AS total_chunks,
    (SELECT COUNT(1) FROM dbo.agent_memory WHERE is_active = 1) AS active_memories,
    (SELECT COUNT(1) FROM dbo.agent_memory) AS total_memory_versions,
    (SELECT COUNT(1) FROM dbo.ai_task_queue WHERE status = N'pending') AS pending_tasks,
    (SELECT COUNT(1) FROM dbo.ai_task_queue WHERE status = N'failed') AS failed_tasks,
    (SELECT COUNT(1) FROM dbo.ai_audit_log WHERE action_type = N'semantic_search') AS semantic_search_count,
    (SELECT AVG(CAST(latency_ms AS FLOAT)) FROM dbo.ai_audit_log WHERE action_type = N'semantic_search') AS avg_search_latency_ms,
    (SELECT SUM(CASE WHEN cache_hit = 1 THEN 1 ELSE 0 END) * 1.0 / NULLIF(COUNT(1), 0)
       FROM dbo.ai_audit_log WHERE action_type = N'semantic_search') AS cache_hit_rate,
    (SELECT AVG(CAST(user_feedback_score AS FLOAT)) FROM dbo.ai_audit_log WHERE user_feedback_score IS NOT NULL) AS avg_feedback_score,
    (SELECT COUNT(1) FROM dbo.ai_optimization_experience WHERE status = N'open') AS open_optimization_tips;
GO

/* ============================================================================
   升级回填：为尚未生成任何向量的历史视频投递 embed_video 任务
   （仅在不存在 pending/running 的 embed_video 任务时插入，重复执行本脚本不会重复排队）
   ============================================================================ */
INSERT INTO dbo.ai_task_queue (video_id, task_type, priority, payload_json)
SELECT
    v.video_id,
    N'embed_video',
    10,
    N'{"reason":"backfill_existing_video"}'
FROM dbo.video v
WHERE NOT EXISTS (
        SELECT 1 FROM dbo.video_embedding e WHERE e.video_id = v.video_id
    )
  AND NOT EXISTS (
        SELECT 1 FROM dbo.ai_task_queue q
        WHERE q.video_id = v.video_id
          AND q.task_type = N'embed_video'
          AND q.status IN (N'pending', N'running')
    );
GO

PRINT N'AI 原生四维度数据库升级脚本执行完成。';
GO
