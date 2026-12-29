# -*- coding: utf-8 -*-
"""
test_ai_engine.py — 离线单元测试（无需数据库 / 无需网络 / 无需 API Key）

运行：
    python test_ai_engine.py
    # 或：python -m unittest test_ai_engine -v

覆盖：
    * 本地语义向量：维度、归一化、确定性、空文本处理
    * 余弦相似度边界情况
    * 同义词扩展：语义相关视频排在无关视频之前
    * 词法命中与非法 vector_json 容错
    * 自动标签规则（含 ai 词边界，不误伤 email/detail）与 max_tags
"""

from __future__ import annotations

import json
import math
import unittest

from ai_engine import (
    LocalSemanticEmbedding,
    cosine_similarity,
    hybrid_rank,
    suggest_auto_tags,
)


class LocalEmbeddingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.emb = LocalSemanticEmbedding()

    def test_dimension_and_normalization(self) -> None:
        vec = self.emb.embed("数据库 SQL 查询与事务")
        self.assertEqual(len(vec), 128)
        self.assertTrue(any(abs(x) > 0 for x in vec))
        norm = math.sqrt(sum(x * x for x in vec))
        self.assertAlmostEqual(norm, 1.0, places=5)

    def test_deterministic(self) -> None:
        self.assertEqual(self.emb.embed("春季植物实验"), self.emb.embed("春季植物实验"))

    def test_empty_text_returns_zero_vector(self) -> None:
        vec = self.emb.embed("   ")
        self.assertEqual(len(vec), 128)
        self.assertEqual(sum(vec), 0.0)

    def test_custom_dimension(self) -> None:
        emb = LocalSemanticEmbedding(dimension=32)
        self.assertEqual(len(emb.embed("向量检索")), 32)

    def test_cosine_similarity_edge_cases(self) -> None:
        self.assertEqual(cosine_similarity([], []), 0.0)
        self.assertEqual(cosine_similarity([1, 2], [1, 2, 3]), 0.0)
        self.assertEqual(cosine_similarity([0, 0], [1, 2]), 0.0)
        self.assertAlmostEqual(cosine_similarity([1, 0], [1, 0]), 1.0, places=6)
        self.assertAlmostEqual(cosine_similarity([1, 0], [0, 1]), 0.0, places=6)


class HybridRankTests(unittest.TestCase):
    def setUp(self) -> None:
        self.emb = LocalSemanticEmbedding()
        self.query = "找关于春天实验的片段"
        self.query_vec = self.emb.embed(self.query)
        self.candidates = [
            {
                "video_id": 1,
                "title": "春季植物发芽观察记录",
                "description": "三月份在实验室和户外记录植物变化",
                "tags": "观察,植物",
                "vector_json": json.dumps(
                    self.emb.embed("春季植物发芽观察记录 观察,植物 三月份在实验室和户外记录植物变化")
                ),
            },
            {
                "video_id": 2,
                "title": "FastAPI 接口开发教程",
                "description": "SQL Server 参数化查询演示",
                "tags": "代码演示",
                "vector_json": json.dumps(
                    self.emb.embed("FastAPI 接口开发教程 代码演示 SQL Server 参数化查询演示")
                ),
            },
        ]

    def test_semantic_related_video_ranks_first(self) -> None:
        results = hybrid_rank(self.query, self.query_vec, self.candidates)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].video["video_id"], 1)
        self.assertGreater(results[0].vector_score, results[1].vector_score)
        self.assertGreaterEqual(results[0].final_score, results[1].final_score)
        self.assertTrue(results[0].matched_reason)

    def test_empty_candidates(self) -> None:
        self.assertEqual(hybrid_rank(self.query, self.query_vec, []), [])

    def test_invalid_vector_json_is_tolerated(self) -> None:
        bad = [dict(self.candidates[0], vector_json="{not-json")]
        results = hybrid_rank("春季植物", self.query_vec, bad)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].vector_score, 0.0)

    def test_lexical_hit_scores_above_lexical_miss(self) -> None:
        hit = [
            {
                "video_id": 3,
                "title": "SQL Server 查询优化",
                "description": "索引与执行计划",
                "tags": "教学,数据库",
                "vector_json": None,
            },
            {
                "video_id": 4,
                "title": "校园风景航拍",
                "description": "周末校园记录",
                "tags": "校园生活",
                "vector_json": None,
            },
        ]
        results = hybrid_rank("SQL Server", self.emb.embed("SQL Server"), hit)
        by_id = {r.video["video_id"]: r for r in results}
        self.assertGreater(by_id[3].lexical_score, by_id[4].lexical_score)
        self.assertGreater(by_id[3].final_score, by_id[4].final_score)


class AutoTagTests(unittest.TestCase):
    def test_spring_experiment_tag(self) -> None:
        tags = suggest_auto_tags("春季植物发芽观察记录", "三月份在实验室和户外记录植物变化")
        self.assertIn("实验", tags)

    def test_fastapi_tutorial_tags(self) -> None:
        tags = suggest_auto_tags("FastAPI 接口开发教程", "SQL Server 参数化查询演示")
        self.assertEqual(tags[:2], ["教学", "代码演示"])

    def test_ai_keyword_word_boundary(self) -> None:
        # "email"/"detail" 中含字母 ai，但不应触发 AI原生 标签
        self.assertEqual(suggest_auto_tags("email detail", "explain the detail"), [])
        self.assertIn("AI原生", suggest_auto_tags("AI原生探索", "向量与智能体"))

    def test_max_tags_limit(self) -> None:
        tags = suggest_auto_tags("FastAPI 接口开发教程", "SQL Server 参数化查询演示", max_tags=1)
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0], "教学")
        self.assertEqual(suggest_auto_tags("教学", "代码", max_tags=0), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
