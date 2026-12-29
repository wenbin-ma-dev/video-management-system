# -*- coding: utf-8 -*-
"""
main_ai.py — AI 增强版兼容入口
==============================

v3.0 起，原独立 AI 服务已并入统一主服务：
    * AI 路由实现位于 ai_routes.py，由 main.py 的 app 自动挂载；
    * 默认启动 `python main.py`（8000 端口）即包含基础视频管理 + 全部 AI 接口；
    * 本文件保留为兼容入口，支持 `uvicorn main_ai:app` 或 `python main_ai.py`
      （默认使用 8001 端口，避免与主服务 8000 冲突）。
"""

from __future__ import annotations

import os

from main import app  # noqa: F401  （统一应用：已包含基础 API + AI 路由 + 前端页面）


if __name__ == "__main__":
    import uvicorn

    from database import env_int

    host = os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = env_int("AI_PORT", 8001, minimum=1, maximum=65535)
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().lower() or "info"
    uvicorn.run(app, host=host, port=port, log_level=log_level)
