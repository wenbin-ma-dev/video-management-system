"""
ai_engine.py
维度一（AI 语义检索）与维度二（智能重排）核心引擎。

特点：
1. 默认内置零依赖 LocalSemanticEmbedding（字符 N-gram + 轻量语义同义词扩展 + L2 归一化），
   无 API Key 也可开箱即用，能理解如“春天实验”与“春季/植物/户外/观察”的语义关联。
2. 支持通过环境变量切换到 OpenAI 兼容向量接口（如 bge / text-embedding-3-small / 本地 Ollama）。
3. 实现 SQL 词法 + 向量余弦相似度 + RRF（倒数排名融合）混合检索，并返回可解释的打分明细。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple


# 轻量领域同义词图（用于离线演示与中文语义桥接；生产环境可替换为真实 Embedding 模型）
SYNONYM_GROUPS: List[Tuple[str, ...]] = [
    ("春天", "春季", "春", "三月", "四月", "发芽", "植物", "花开", "自然", "户外"),
    ("实验", "试验", "观测", "观察", "记录", "操作", "演示", "验证", "实验室", "步骤"),
    ("代码", "编程", "程序", "开发", "python", "sql", "算法", "调试", "演示", "脚本"),
    ("讲座", "课程", "教学", "讲解", "分享", "报告", "课堂", "老师", "学习", "教程"),
    ("校园", "学校", "生活", "日常", "社团", "活动", "操场", "宿舍", "同学", "vlog"),
    ("数据库", "sql", "表", "查询", "索引", "事务", "存储过程", "视图", "向量", "rag"),
    ("ai", "人工智能", "智能体", "agent", "模型", "llm", "向量", "语义", "记忆", "嵌入"),
]


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _keyword_in_text(text: str, keyword: str) -> bool:
    """中文/词组按子串匹配；纯英文数字关键字按词边界匹配，避免 ai 命中 email、detail。"""
    kw = keyword.lower()
    if re.fullmatch(r"[a-z0-9_]+", kw):
        return re.search(r"(?<![a-z0-9_])" + re.escape(kw) + r"(?![a-z0-9_])", text) is not None
    return kw in text


def content_hash(text: str) -> str:
    return hashlib.sha256(_normalize_text(text).encode("utf-8")).hexdigest()


def _tokenize_with_synonyms(text: str) -> List[str]:
    norm = _normalize_text(text)
    if not norm:
        return []

    tokens: List[str] = []
    # 基础英文/数字词
    tokens.extend(re.findall(r"[a-z0-9_]+", norm))

    # 中文字符 1/2/3-gram
    zh_chars = re.findall(r"[\u4e00-\u9fff]+", norm)
    for seg in zh_chars:
        if len(seg) == 1:
            tokens.append(seg)
        else:
            for n in (2, 3):
                for i in range(max(0, len(seg) - n + 1)):
                    tokens.append(seg[i : i + n])

    # 轻量同义词扩展（赋予语义关联能力）
    expanded: List[str] = list(tokens)
    for group in SYNONYM_GROUPS:
        if any(_keyword_in_text(norm, word) for word in group):
            for word in group:
                expanded.append(f"syn:{word}")
    return expanded


def _hash_bucket(token: str, dim: int) -> Tuple[int, float]:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(digest, "big")
    idx = val % dim
    sign = 1.0 if ((val >> 1) & 1) == 0 else -1.0
    return idx, sign


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class EmbeddingProvider:
    """统一向量生成接口。"""

    model_name: str = "local-semantic-v1"
    dimension: int = 128

    def embed(self, text: str) -> List[float]:
        raise NotImplementedError


class LocalSemanticEmbedding(EmbeddingProvider):
    """零依赖本地向量模型（适合教学演示、离线运行与单元测试）。"""

    def __init__(self, dimension: int = 128) -> None:
        self.model_name = "local-semantic-v1"
        self.dimension = dimension

    def embed(self, text: str) -> List[float]:
        vec = [0.0] * self.dimension
        tokens = _tokenize_with_synonyms(text)
        if not tokens:
            return vec
        for tok in tokens:
            weight = 1.35 if tok.startswith("syn:") else 1.0
            idx, sign = _hash_bucket(tok, self.dimension)
            vec[idx] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [round(v / norm, 6) for v in vec]
        return vec


class OpenAICompatibleEmbedding(EmbeddingProvider):
    """OpenAI / Ollama / vLLM 兼容向量接口。"""

    def __init__(self, api_base: str, api_key: str, model_name: str, timeout: int = 15) -> None:
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model_name = model_name
        self.timeout = timeout
        self.dimension = 0

    def embed(self, text: str) -> List[float]:
        url = f"{self.api_base}/embeddings"
        payload = json.dumps({"model": self.model_name, "input": text}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        try:
            vec = [float(x) for x in data["data"][0]["embedding"]]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError("Embedding 接口返回格式不符合 OpenAI /embeddings 约定") from exc
        if not vec:
            raise ValueError("Embedding 接口返回了空向量")
        if not all(math.isfinite(x) for x in vec):
            raise ValueError("Embedding 接口返回了非有限数值")
        self.dimension = len(vec)
        return vec


def get_embedding_provider() -> EmbeddingProvider:
    api_base = os.getenv("EMBEDDING_API_BASE", "").strip()
    api_key = os.getenv("EMBEDDING_API_KEY", "").strip()
    model = os.getenv("EMBEDDING_MODEL", "").strip()
    if api_base and model:
        try:
            timeout = int(os.getenv("EMBEDDING_TIMEOUT", "15"))
        except ValueError:
            timeout = 15
        return OpenAICompatibleEmbedding(
            api_base=api_base,
            api_key=api_key,
            model_name=model,
            timeout=max(1, min(timeout, 120)),
        )
    try:
        dimension = int(os.getenv("LOCAL_EMBEDDING_DIM", "128"))
    except ValueError:
        dimension = 128
    return LocalSemanticEmbedding(dimension=max(8, min(dimension, 4096)))


def suggest_auto_tags(title: str, description: str, max_tags: int = 4) -> List[str]:
    """轻量规则 + 语义簇自动标签建议（供库内智能 Worker 使用）。"""
    if max_tags <= 0:
        return []
    text = _normalize_text(f"{title} {description}")
    tag_rules = [
        ("实验", ("实验", "试验", "实验室", "观察", "观测")),
        ("教学", ("教学", "课程", "讲解", "教程", "课堂", "学习")),
        ("代码演示", ("代码", "python", "sql", "mysql", "sqlserver", "程序", "开发", "脚本", "demo")),
        ("讲座", ("讲座", "报告", "分享", "演讲")),
        ("校园生活", ("校园", "生活", "日常", "社团", "操场", "vlog")),
        ("AI原生", ("ai", "向量", "智能体", "agent", "rag", "语义", "记忆")),
    ]
    matched: List[str] = []
    for tag, keywords in tag_rules:
        if any(_keyword_in_text(text, k) for k in keywords):
            matched.append(tag)
        if len(matched) >= max_tags:
            break
    return matched


@dataclass
class RankedVideo:
    video: Dict
    final_score: float
    vector_score: float
    lexical_score: float
    chunk_score: float
    rrf_score: float
    matched_reason: str


def _lexical_score(query: str, title: str, description: str, tags: str) -> float:
    q = _normalize_text(query)
    if not q:
        return 0.0
    hay_title = _normalize_text(title)
    hay_desc = _normalize_text(description)
    hay_tags = _normalize_text(tags)
    score = 0.0
    if q in hay_title:
        score += 1.0
    if q in hay_tags:
        score += 0.8
    if q in hay_desc:
        score += 0.5

    # 分词命中加分
    q_tokens = [t for t in _tokenize_with_synonyms(q) if not t.startswith("syn:")]
    if q_tokens:
        hits = sum(1 for t in set(q_tokens) if t in hay_title or t in hay_desc or t in hay_tags)
        score += min(1.0, hits / max(1, len(set(q_tokens))))
    return round(min(1.0, score), 4)


def hybrid_rank(
    query: str,
    query_vec: Sequence[float],
    candidates: List[Dict],
    chunk_scores: Optional[Dict[int, float]] = None,
    alpha_vec: float = 0.55,
    alpha_lex: float = 0.30,
    alpha_chunk: float = 0.15,
    rrf_k: int = 60,
) -> List[RankedVideo]:
    """
    混合检索 + RRF（Reciprocal Rank Fusion）智能重排。
    返回按 final_score 降序排列的 RankedVideo 列表，附带完整可解释分数。
    """
    chunk_scores = chunk_scores or {}
    if not candidates:
        return []

    raw_items: List[Tuple[Dict, float, float, float]] = []
    for item in candidates:
        vid = int(item["video_id"])
        vec_json = item.get("vector_json")
        v_score = 0.0
        if vec_json:
            try:
                vec = json.loads(vec_json)
                v_score = max(0.0, cosine_similarity(query_vec, vec))
            except (TypeError, ValueError):
                v_score = 0.0
        l_score = _lexical_score(
            query,
            item.get("title", ""),
            item.get("description", ""),
            item.get("tags", ""),
        )
        c_score = max(0.0, float(chunk_scores.get(vid, 0.0)))
        raw_items.append((item, round(v_score, 4), round(l_score, 4), round(c_score, 4)))

    # 计算向量排名和词法排名以进行 RRF 融合
    vec_order = sorted(range(len(raw_items)), key=lambda i: raw_items[i][1], reverse=True)
    lex_order = sorted(range(len(raw_items)), key=lambda i: raw_items[i][2], reverse=True)
    vec_rank = {idx: r + 1 for r, idx in enumerate(vec_order)}
    lex_rank = {idx: r + 1 for r, idx in enumerate(lex_order)}

    ranked: List[RankedVideo] = []
    for idx, (item, v_score, l_score, c_score) in enumerate(raw_items):
        rrf = 1.0 / (rrf_k + vec_rank[idx]) + 1.0 / (rrf_k + lex_rank[idx])
        weighted = alpha_vec * v_score + alpha_lex * l_score + alpha_chunk * c_score
        # 将 RRF 与加权分数结合，兼顾排序稳定性与语义置信度
        final = round(0.75 * weighted + 0.25 * (rrf * (rrf_k + 1) / 2.0), 4)

        reasons: List[str] = []
        if v_score >= 0.35:
            reasons.append("向量语义高度相关")
        elif v_score >= 0.15:
            reasons.append("向量语义弱相关")
        if l_score >= 0.5:
            reasons.append("标题/标签词法命中")
        if c_score >= 0.2:
            reasons.append("时间片段/字幕命中")
        if not reasons:
            reasons.append("综合候选召回")

        ranked.append(
            RankedVideo(
                video=item,
                final_score=final,
                vector_score=v_score,
                lexical_score=l_score,
                chunk_score=c_score,
                rrf_score=round(rrf, 6),
                matched_reason=" + ".join(reasons),
            )
        )

    ranked.sort(key=lambda x: x.final_score, reverse=True)
    return ranked
