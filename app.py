#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
映集 · 视频数据管理系统 命令行客户端（整合版）
================================================

与 Web 端共用同一个 SQL Server 数据库（video_mgmt）与连接配置（database.py）：
    * 查看所有视频       → 查询视图 dbo.v_video_detail（STUFF + FOR XML PATH 标签拼接）
    * 上传新视频         → 调用存储过程 dbo.sp_add_video_web（多标签，事务保证原子性）
    * 数据统计           → 按上传者 / 标签聚合统计

运行：
    pip install pyodbc
    python app.py

数据库连接参数通过环境变量配置（见 database.py）：
    DB_SERVER 默认 localhost\\SQLEXPRESS，DB_NAME 默认 video_mgmt，
    未设置 DB_USER 时使用 Windows 集成认证。
"""

from __future__ import annotations

import sys
from typing import Any, Dict, List, Optional, Tuple

from database import DatabaseConnectionError, open_connection, safe_error


# ================= 1. 连接 =================
def get_connection() -> Any:
    try:
        return open_connection()
    except DatabaseConnectionError as exc:
        print("数据库连接失败，请检查配置！\n错误信息：%s" % exc)
        return None
    except Exception as exc:
        print("数据库连接初始化失败：%s" % safe_error(exc))
        return None


# ================= 2. 工具 =================
def format_duration(seconds: Any) -> str:
    try:
        total = max(0, int(seconds or 0))
    except (TypeError, ValueError):
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%d小时%02d分%02d秒" % (hours, minutes, secs)
    if minutes:
        return "%d分%02d秒" % (minutes, secs)
    return "%d秒" % secs


def read_line(prompt: str) -> Optional[str]:
    """读取一行输入；遇到 EOF / Ctrl+C 返回 None。"""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def fetch_users(cursor: Any) -> List[Tuple[int, str, str]]:
    cursor.execute("SELECT user_id, username, role FROM dbo.[user] ORDER BY user_id")
    return [(int(row[0]), str(row[1]), str(row[2] or "")) for row in cursor.fetchall()]


def fetch_tags(cursor: Any) -> List[Tuple[int, str]]:
    cursor.execute("SELECT tag_id, tag_name FROM dbo.tag ORDER BY tag_id")
    return [(int(row[0]), str(row[1])) for row in cursor.fetchall()]


# ================= 3. 核心功能 1：查看视频详情（调用视图） =================
def show_videos() -> None:
    conn = get_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        print("\n" + "=" * 92)
        print("视频列表 (数据来自数据库视图 dbo.v_video_detail)")
        print("=" * 92)
        print("%-5s | %-32s | %-12s | %-10s | %s" % ("ID", "标题", "时长", "上传者", "标签"))
        print("-" * 92)

        cursor.execute(
            "SELECT video_id, 视频标题, 时长, 上传者, 标签列表 "
            "FROM dbo.v_video_detail ORDER BY video_id"
        )
        rows = cursor.fetchall()
        if not rows:
            print("（暂无视频，请先执行 db_setup.sql / seed_data.sql 或上传新视频）")
        for row in rows:
            title = str(row[1] or "")
            uploader = str(row[3] or "")
            tags = row[4] if row[4] else "无标签"
            print("%-5s | %-32s | %-12s | %-10s | %s" % (row[0], title, format_duration(row[2]), uploader, tags))
        print("-" * 92)
        print("共 %d 条视频" % len(rows))
        print("=" * 92 + "\n")
    except Exception as exc:
        print("查询失败: %s" % safe_error(exc))
    finally:
        conn.close()


# ================= 4. 核心功能 2：上传新视频（调用存储过程，多标签 + 事务） =================
def upload_video() -> None:
    conn = get_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        print("\n--- 上传新视频 ---")
        title = read_line("请输入视频标题: ")
        if title is None:
            return
        title = title.strip()
        if not title:
            print("标题不能为空，操作取消。")
            return
        if len(title) > 200:
            print("标题不能超过 200 个字符，操作取消。")
            return

        file_path = read_line("请输入播放地址 (http(s)://... 或 /videos/xxx.mp4): ")
        if file_path is None:
            return
        file_path = file_path.strip()
        if not file_path:
            print("播放地址不能为空，操作取消。")
            return
        if len(file_path) > 500:
            print("播放地址不能超过 500 个字符，操作取消。")
            return

        duration_str = read_line("请输入视频时长(秒，可直接回车默认 0): ")
        if duration_str is None:
            return
        duration_str = duration_str.strip()
        if not duration_str:
            duration = 0
        else:
            try:
                duration = int(duration_str)
            except ValueError:
                print("时长必须是整数，操作取消。")
                return
            if duration < 0:
                print("时长不能为负数，操作取消。")
                return

        description = read_line("请输入视频简介(可留空): ")
        if description is None:
            return
        description = description.strip() or None

        users = fetch_users(cursor)
        if not users:
            print("数据库中没有用户，请先执行 db_setup.sql。")
            return
        print("\n可选上传者:")
        default_uploader: Optional[int] = None
        for user_id, username, role in users:
            print("  %d - %s (%s)" % (user_id, username, role or "-"))
            if default_uploader is None and role.lower() == "admin":
                default_uploader = user_id
        if default_uploader is None:
            default_uploader = users[0][0]
        uploader_str = read_line("请选择上传者ID (回车默认 %d): " % default_uploader)
        if uploader_str is None:
            return
        uploader_str = uploader_str.strip()
        if not uploader_str:
            uploader_id = default_uploader
        else:
            try:
                uploader_id = int(uploader_str)
            except ValueError:
                print("上传者ID必须是数字，操作取消。")
                return
            if uploader_id not in [u[0] for u in users]:
                print("上传者不存在，操作取消。")
                return

        tags = fetch_tags(cursor)
        print("\n可选标签:")
        if tags:
            print("  " + " | ".join("%d-%s" % (tag_id, name) for tag_id, name in tags))
        else:
            print("  （暂无标签）")
        tag_input = read_line("请选择标签ID或输入新标签名(逗号分隔，可留空；如 1,4 或 新标签): ")
        if tag_input is None:
            return
        tag_names: List[str] = []
        tag_map = {tag_id: name for tag_id, name in tags}
        for raw in tag_input.replace("，", ",").split(","):
            token = raw.strip()
            if not token:
                continue
            if token.isdigit():
                tag_id = int(token)
                if tag_id not in tag_map:
                    print("标签ID %d 不存在，操作取消。" % tag_id)
                    return
                name = tag_map[tag_id]
            else:
                name = token
                if len(name) > 50:
                    print("单个标签不能超过 50 个字符，操作取消。")
                    return
            if name not in tag_names:
                tag_names.append(name)
        if len(tag_names) > 20:
            print("一条视频最多添加 20 个标签，操作取消。")
            return
        tags_value = ",".join(tag_names) if tag_names else None

        cursor.execute(
            "{CALL dbo.sp_add_video_web (?, ?, ?, ?, ?, ?)}",
            (title, file_path, description, duration, uploader_id, tags_value),
        )
        new_video_id = None
        while True:
            if cursor.description:
                row = cursor.fetchone()
                if row is not None and row[0] is not None:
                    try:
                        new_video_id = int(row[0])
                    except (TypeError, ValueError):
                        new_video_id = None
            try:
                if not cursor.nextset():
                    break
            except Exception:
                break
        conn.commit()
        print()
        print("视频《%s》上传成功（video_id=%s），标签：%s" % (title, new_video_id, tags_value or "无标签"))
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        print("上传失败，事务已回滚。错误: %s" % safe_error(exc))
    finally:
        conn.close()


# ================= 5. 核心功能 3：数据统计（聚合查询） =================
def show_stats() -> None:
    conn = get_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        print("\n--- 数据统计 ---")
        cursor.execute("SELECT COUNT_BIG(*), COALESCE(SUM(duration), 0) FROM dbo.video")
        row = cursor.fetchone()
        print("视频总数：%d 条，总时长：%s" % (int(row[0]), format_duration(row[1])))

        print("\n按上传者统计：")
        cursor.execute(
            "SELECT u.username, COUNT(v.video_id) AS video_count "
            "FROM dbo.[user] u LEFT JOIN dbo.video v ON v.uploader_id = u.user_id "
            "GROUP BY u.username ORDER BY video_count DESC, u.username ASC"
        )
        uploader_rows = cursor.fetchall()
        if not uploader_rows:
            print("  （暂无用户）")
        for username, count in uploader_rows:
            print("  %-12s %d 条" % (username, int(count)))

        print("\n按标签统计：")
        cursor.execute(
            "SELECT t.tag_name, COUNT(vt.video_id) AS video_count "
            "FROM dbo.tag t LEFT JOIN dbo.video_tag vt ON vt.tag_id = t.tag_id "
            "GROUP BY t.tag_name ORDER BY video_count DESC, t.tag_name ASC"
        )
        tag_rows = cursor.fetchall()
        if not tag_rows:
            print("  （暂无标签）")
        for tag_name, count in tag_rows:
            print("  %-12s %d 条" % (tag_name, int(count)))
        print()
    except Exception as exc:
        print("统计失败: %s" % safe_error(exc))
    finally:
        conn.close()


# ================= 6. 主程序菜单 =================
def main() -> None:
    while True:
        print("欢迎使用 映集 · 视频数据管理系统（命令行客户端）")
        print("1. 查看所有视频 (测试视图查询 v_video_detail)")
        print("2. 上传新视频 (测试存储过程 sp_add_video_web 与事务)")
        print("3. 数据统计 (按上传者 / 标签聚合)")
        print("0. 退出系统")
        choice = read_line("请输入选项: ")
        if choice is None:
            print("再见！")
            break
        choice = choice.strip()
        if choice == "1":
            show_videos()
        elif choice == "2":
            upload_video()
        elif choice == "3":
            show_stats()
        elif choice == "0":
            print("再见！")
            break
        else:
            print("无效选项，请重新输入。\n")


if __name__ == "__main__":
    main()
