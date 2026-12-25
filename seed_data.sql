-- ============================================================================
-- 映集 · 可选示例数据（本地示例视频，可播放）
-- ============================================================================
-- 为 video_mgmt 补充 2 条本地示例视频及标签关联（可按需执行）。
-- 幂等：按标题去重，重复执行不会重复插入；已有同名视频时跳过；不会修改或删除已有视频。
-- 用法：
--     sqlcmd -S localhost\SQLEXPRESS -E -d master -i seed_data.sql -f 65001 -b
-- 示例视频文件位于项目目录 videos/ 下，由 main.py 以 /videos 路径提供访问。
-- ============================================================================

USE video_mgmt;
GO

SET NOCOUNT ON;
GO

DECLARE @admin_id INT;
DECLARE @teacher_id INT;
DECLARE @v1 INT;
DECLARE @v2 INT;

SELECT @admin_id = user_id FROM dbo.[user] WHERE username = N'管理员';
SELECT @teacher_id = user_id FROM dbo.[user] WHERE username = N'张老师';

IF @admin_id IS NULL
BEGIN
    SELECT TOP 1 @admin_id = user_id FROM dbo.[user] ORDER BY user_id;
END
IF @teacher_id IS NULL
BEGIN
    SET @teacher_id = @admin_id;
END

IF @admin_id IS NULL
BEGIN
    RAISERROR(N'[user] 表中没有用户，请先执行 db_setup.sql。', 16, 1);
END
ELSE
BEGIN
    -- 示例 1：Big Buck Bunny 片段（本地文件 /videos/sample_big_buck_bunny.mp4）
    IF NOT EXISTS (SELECT 1 FROM dbo.video WHERE title = N'示例影片：Big Buck Bunny（片段）')
    BEGIN
        INSERT INTO dbo.video (title, description, file_path, duration, uploader_id)
        VALUES (
            N'示例影片：Big Buck Bunny（片段）',
            N'本地示例视频：10 秒动画短片，用于验证“发现 → 播放 → 后台”全链路。',
            N'/videos/sample_big_buck_bunny.mp4',
            10,
            @admin_id
        );
        SET @v1 = SCOPE_IDENTITY();
        INSERT INTO dbo.video_tag (video_id, tag_id)
        SELECT @v1, tag_id FROM dbo.tag WHERE tag_name IN (N'教学', N'代码演示');
    END

    -- 示例 2：Flower 延时摄影（本地文件 /videos/sample_flower.mp4）
    IF NOT EXISTS (SELECT 1 FROM dbo.video WHERE title = N'示例影片：Flower（花朵延时）')
    BEGIN
        INSERT INTO dbo.video (title, description, file_path, duration, uploader_id)
        VALUES (
            N'示例影片：Flower（花朵延时）',
            N'本地示例视频：花朵开放的延时摄影，用于演示多标签与标签筛选。',
            N'/videos/sample_flower.mp4',
            5,
            @teacher_id
        );
        SET @v2 = SCOPE_IDENTITY();
        INSERT INTO dbo.video_tag (video_id, tag_id)
        SELECT @v2, tag_id FROM dbo.tag WHERE tag_name IN (N'教学', N'实验');
    END
END
GO

-- 查看结果
SELECT video_id, title, duration, file_path, uploader_id FROM dbo.video ORDER BY video_id;
GO
