-- ============================================================================
-- 映集 · 视频数据管理系统 数据库安装 / 升级脚本（整合版）
-- ============================================================================
-- 目标环境：Microsoft SQL Server 2008 及以上（已在 SQL Server 2019 Express 验证）
-- 特性    ：幂等，可重复执行；只创建/重建数据库对象，不删除、不清空任何已有数据。
-- 用法    （Windows 身份认证，Windows PowerShell）：
--     sqlcmd -S localhost\SQLEXPRESS -E -d master -i db_setup.sql -f 65001 -b
--   如使用 SQL 登录，把 -E 换成 -U 用户名 -P 密码。
--
-- 数据库对象：
--   dbo.[user]           用户（student / teacher / admin）
--   dbo.video            视频（file_path 同时作为 Web 播放地址）
--   dbo.tag              标签
--   dbo.video_tag        视频-标签 多对多桥接表（联合主键）
--   v_video_detail       视频详情视图（STUFF + FOR XML PATH 拼接标签）
--   sp_add_video         旧版单标签存储过程（原有 5 参数签名，向后兼容）
--   sp_add_video_web     新版多标签存储过程（Web API 使用）
-- ============================================================================

-- ========== 0. 建库 ==========
IF DB_ID(N'video_mgmt') IS NULL
BEGIN
    CREATE DATABASE video_mgmt;
END
GO

USE video_mgmt;
GO

SET ANSI_NULLS ON;
SET QUOTED_IDENTIFIER ON;
GO

-- ========== 1. 建表（不存在才创建） ==========
IF OBJECT_ID(N'[dbo].[user]', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.[user] (
        user_id INT IDENTITY(1,1) PRIMARY KEY,
        username NVARCHAR(50) NOT NULL UNIQUE,
        role NVARCHAR(20) DEFAULT N'student' CHECK (role IN (N'student', N'teacher', N'admin')),
        created_at DATETIME DEFAULT GETDATE()
    );
END
GO

IF OBJECT_ID(N'[dbo].[video]', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.video (
        video_id INT IDENTITY(1,1) PRIMARY KEY,
        title NVARCHAR(200) NOT NULL,
        description NVARCHAR(MAX) NULL,
        file_path NVARCHAR(500) NOT NULL,
        duration INT NOT NULL CONSTRAINT df_video_duration DEFAULT (0) CHECK (duration >= 0),
        uploader_id INT NOT NULL,
        upload_time DATETIME DEFAULT GETDATE(),
        CONSTRAINT fk_video_uploader FOREIGN KEY (uploader_id)
            REFERENCES dbo.[user](user_id) ON DELETE CASCADE
    );
END
GO

IF OBJECT_ID(N'[dbo].[tag]', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.tag (
        tag_id INT IDENTITY(1,1) PRIMARY KEY,
        tag_name NVARCHAR(50) NOT NULL UNIQUE
    );
END
GO

IF OBJECT_ID(N'[dbo].[video_tag]', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.video_tag (
        video_id INT NOT NULL,
        tag_id INT NOT NULL,
        PRIMARY KEY (video_id, tag_id),
        CONSTRAINT fk_vt_video FOREIGN KEY (video_id)
            REFERENCES dbo.video(video_id) ON DELETE CASCADE,
        CONSTRAINT fk_vt_tag FOREIGN KEY (tag_id)
            REFERENCES dbo.tag(tag_id) ON DELETE CASCADE
    );
END
GO

-- ========== 2. 索引（不存在才创建） ==========
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'idx_video_upload_time' AND object_id = OBJECT_ID(N'[dbo].[video]')
)
BEGIN
    CREATE NONCLUSTERED INDEX idx_video_upload_time ON dbo.video(upload_time DESC);
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'idx_video_tag_tagid' AND object_id = OBJECT_ID(N'[dbo].[video_tag]')
)
BEGIN
    CREATE NONCLUSTERED INDEX idx_video_tag_tagid ON dbo.video_tag(tag_id);
END
GO

-- ========== 3. 视图：视频详情（标签拼接为一行） ==========
IF OBJECT_ID(N'[dbo].[v_video_detail]', N'V') IS NOT NULL
    DROP VIEW dbo.v_video_detail;
GO

CREATE VIEW dbo.v_video_detail AS
SELECT
    v.video_id,
    v.title AS 视频标题,
    v.duration AS 时长,
    u.username AS 上传者,
    STUFF((
        SELECT N', ' + t2.tag_name
        FROM dbo.video_tag vt2
        JOIN dbo.tag t2 ON vt2.tag_id = t2.tag_id
        WHERE vt2.video_id = v.video_id
        ORDER BY t2.tag_name
        FOR XML PATH(''), TYPE
    ).value('.', 'NVARCHAR(MAX)'), 1, 2, N'') AS 标签列表
FROM dbo.video v
JOIN dbo.[user] u ON v.uploader_id = u.user_id;
GO

-- ========== 4. 存储过程：旧版单标签 sp_add_video（保持原 5 参数签名） ==========
IF OBJECT_ID(N'[dbo].[sp_add_video]', N'P') IS NOT NULL
    DROP PROCEDURE dbo.sp_add_video;
GO

CREATE PROCEDURE dbo.sp_add_video
    @title NVARCHAR(200),
    @file_path NVARCHAR(500),
    @duration INT,
    @uploader_id INT,
    @tag_id INT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    SET @title = LTRIM(RTRIM(ISNULL(@title, N'')));
    SET @file_path = LTRIM(RTRIM(ISNULL(@file_path, N'')));
    IF @title = N'' OR @file_path = N''
    BEGIN
        RAISERROR(N'标题和播放地址不能为空。', 16, 1);
        RETURN;
    END
    IF @duration IS NULL OR @duration < 0
    BEGIN
        RAISERROR(N'时长必须是不小于 0 的整数。', 16, 1);
        RETURN;
    END

    BEGIN TRANSACTION;
    BEGIN TRY
        INSERT INTO dbo.video (title, file_path, duration, uploader_id)
        VALUES (@title, @file_path, @duration, @uploader_id);
        DECLARE @new_video_id INT;
        SET @new_video_id = SCOPE_IDENTITY();
        INSERT INTO dbo.video_tag (video_id, tag_id)
        VALUES (@new_video_id, @tag_id);
        COMMIT TRANSACTION;
        SELECT @new_video_id AS video_id;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
        DECLARE @err_msg NVARCHAR(4000);
        SET @err_msg = ERROR_MESSAGE();
        RAISERROR(N'%s', 16, 1, @err_msg);
    END CATCH
END;
GO

-- ========== 5. 存储过程：新版多标签 sp_add_video_web（Web API 使用） ==========
-- 说明：
--   * @tags 为逗号/顿号/分号分隔的标签名列表，可空（表示不打标签）。
--   * 标签不存在时自动写入 tag 表；同一视频重复标签自动跳过。
--   * 整个“插入视频 + 写入标签 + 关联标签”过程在一个事务内，任一失败全部回滚。
--   * 返回新视频 ID（video_id）。
IF OBJECT_ID(N'[dbo].[sp_add_video_web]', N'P') IS NOT NULL
    DROP PROCEDURE dbo.sp_add_video_web;
GO

CREATE PROCEDURE dbo.sp_add_video_web
    @title NVARCHAR(200),
    @file_path NVARCHAR(500),
    @description NVARCHAR(MAX),
    @duration INT,
    @uploader_id INT,
    @tags NVARCHAR(4000)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    SET @title = LTRIM(RTRIM(ISNULL(@title, N'')));
    SET @file_path = LTRIM(RTRIM(ISNULL(@file_path, N'')));
    IF @title = N'' OR @file_path = N''
    BEGIN
        RAISERROR(N'标题和播放地址不能为空。', 16, 1);
        RETURN;
    END
    IF @duration IS NULL
        SET @duration = 0;
    IF @duration < 0
    BEGIN
        RAISERROR(N'时长必须是不小于 0 的整数。', 16, 1);
        RETURN;
    END
    IF NOT EXISTS (SELECT 1 FROM dbo.[user] WHERE user_id = @uploader_id)
    BEGIN
        RAISERROR(N'上传者不存在：@uploader_id=%d', 16, 1, @uploader_id);
        RETURN;
    END

    DECLARE @new_video_id INT;
    DECLARE @rest NVARCHAR(4000);
    DECLARE @comma_pos INT;
    DECLARE @raw_name NVARCHAR(4000);
    DECLARE @tag_name NVARCHAR(4000);
    DECLARE @tag_id INT;

    BEGIN TRANSACTION;
    BEGIN TRY
        INSERT INTO dbo.video (title, description, file_path, duration, uploader_id)
        VALUES (@title, @description, @file_path, @duration, @uploader_id);
        SET @new_video_id = SCOPE_IDENTITY();

        -- 统一各种分隔符，再逐个拆分
        SET @rest = ISNULL(@tags, N'');
        SET @rest = REPLACE(@rest, N'，', N',');
        SET @rest = REPLACE(@rest, N'、', N',');
        SET @rest = REPLACE(@rest, N'；', N',');
        SET @rest = REPLACE(@rest, N';', N',');
        SET @rest = REPLACE(@rest, NCHAR(13), N',');
        SET @rest = REPLACE(@rest, NCHAR(10), N',');

        WHILE @rest IS NOT NULL AND LEN(LTRIM(RTRIM(@rest))) > 0
        BEGIN
            SET @comma_pos = CHARINDEX(N',', @rest);
            IF @comma_pos = 0
            BEGIN
                SET @raw_name = @rest;
                SET @rest = NULL;
            END
            ELSE
            BEGIN
                SET @raw_name = LEFT(@rest, @comma_pos - 1);
                SET @rest = SUBSTRING(@rest, @comma_pos + 1, LEN(@rest));
            END

            SET @tag_name = LTRIM(RTRIM(@raw_name));
            IF @tag_name IS NOT NULL AND @tag_name <> N''
            BEGIN
                IF LEN(@tag_name) > 50
                BEGIN
                    RAISERROR(N'单个标签不能超过 50 个字符。', 16, 1);
                END

                SET @tag_id = NULL;
                SELECT @tag_id = tag_id FROM dbo.tag WHERE tag_name = @tag_name;
                IF @tag_id IS NULL
                BEGIN
                    INSERT INTO dbo.tag (tag_name) VALUES (@tag_name);
                    SET @tag_id = SCOPE_IDENTITY();
                END

                IF NOT EXISTS (
                    SELECT 1 FROM dbo.video_tag
                    WHERE video_id = @new_video_id AND tag_id = @tag_id
                )
                BEGIN
                    INSERT INTO dbo.video_tag (video_id, tag_id)
                    VALUES (@new_video_id, @tag_id);
                END
            END
        END

        COMMIT TRANSACTION;
        SELECT @new_video_id AS video_id;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
        DECLARE @err_msg_web NVARCHAR(4000);
        SET @err_msg_web = ERROR_MESSAGE();
        RAISERROR(N'%s', 16, 1, @err_msg_web);
    END CATCH
END;
GO

-- ========== 6. 基础数据（仅当表为空时插入，不会影响已有数据） ==========
IF NOT EXISTS (SELECT 1 FROM dbo.[user])
BEGIN
    INSERT INTO dbo.[user] (username, role) VALUES
        (N'管理员', N'admin'),
        (N'张老师', N'teacher'),
        (N'同学甲', N'student');
END
GO

IF NOT EXISTS (SELECT 1 FROM dbo.tag)
BEGIN
    INSERT INTO dbo.tag (tag_name) VALUES
        (N'教学'),
        (N'实验'),
        (N'讲座'),
        (N'代码演示'),
        (N'校园生活');
END
GO
