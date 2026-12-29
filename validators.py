# -*- coding: utf-8 -*-
"""
validators.py — 业务输入校验公共模块
====================================
供基础 API（main.py）、AI API（ai_routes.py）共用，保证两个入口对
标签、播放地址、标题等字段的规范化与校验规则完全一致。
"""

from __future__ import annotations

import re
from typing import List, Optional
from urllib.parse import urlparse

TAG_SPLIT_RE = re.compile(r"[,，、;；\n\r]+")
MAX_TAGS_PER_VIDEO = 20
MAX_TAG_LENGTH = 50


def split_tag_names(raw: Optional[str]) -> List[str]:
    """把逗号/顿号/分号分隔的标签字符串拆成去重后的标签名列表。"""
    if not raw:
        return []
    names: List[str] = []
    seen = set()
    for piece in TAG_SPLIT_RE.split(str(raw)):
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
