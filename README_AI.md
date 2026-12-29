# 视频管理系统 · v3.0 AI 增强说明（四维度升级）

本目录（项目根目录）在原有 `SQL Server + pyodbc + FastAPI` 视频管理系统基础上，完成四维度 AI 增强，并已并入统一主服务：

- **基础系统兼容保留**：`user / video / tag / video_tag`、`v_video_detail`、`sp_add_video`、`sp_add_video_web` 及原有页面 / API 全部保留；
- **统一应用**：AI 路由位于 `ai_routes.py`，由 `main.py` 的 FastAPI 应用自动挂载；`python main.py`（8000 端口）即包含基础能力 + AI 能力 + AI 实验室页面；
- **兼容入口**：`main_ai.py` 保留为兼容启动文件，`python main_ai.py` 或 `uvicorn main_ai:app` 默认使用 8001 端口（`AI_PORT` 可改），启动的仍是同一套统一应用。

## 一、四维度改造对照

| 维度 | 实现 | 核心新增对象 / 文件 |
| --- | --- | --- |
| **一、关系模型 → AI 语义检索** | SQL 词法 + 视频级向量余弦 + 字幕片段向量 + RRF 倒数排名融合；轻量抽取式 RAG | `dbo.video_embedding`、`dbo.video_chunk`、`ai_engine.py`、`GET /api/search/semantic`、`POST /api/rag/ask`、`ai.html` |
| **二、传统计算 → 库内智能** | 模型注册表 + 触发器自动入队 + 存储过程增强 + Worker 原子消费回写 | `dbo.ai_model_registry`、`dbo.ai_task_queue`、`dbo.tr_video_ai_enqueue`、`dbo.sp_add_video_ai`、`in_db_worker.py` |
| **三、事务与持久化 → 智能体记忆** | 多模态资产 + 长期 / 共享 / 版本化记忆链（`version`、`is_active`、`parent_memory_id`）+ 回滚 | `dbo.video_multimodal_asset`、`dbo.agent_memory`、`dbo.sp_save_agent_memory`、`/api/memories` |
| **四、传统运维 → 自治与可观测** | 全链路审计 + 查询结果缓存 + 低分 / 慢查询自动沉淀优化经验 + 指标视图 | `dbo.ai_audit_log`、`dbo.ai_mv_query_cache`、`dbo.ai_optimization_experience`、`dbo.v_ai_observability_dashboard` |

## 二、文件清单

- `ai_engine.py`：统一 Embedding 接口。默认内置零依赖离线向量引擎（中文字符 2/3-gram + 英文数字词 + 轻量同义词扩展 + 哈希桶，L2 归一化，默认 128 维）；可通过环境变量切换 OpenAI 兼容 `/embeddings` 接口（OpenAI / Ollama / vLLM 等）。同时提供自动标签建议、词法打分与 RRF 混合重排。
- `in_db_worker.py`：AI 任务队列 Worker。负责 `embed_video`、`auto_tag`、`embed_chunks`，回写向量 / 标签 / 多模态资产并写审计日志；可单独运行 `python in_db_worker.py`。
- `ai_routes.py`：全部 AI HTTP 路由实现（语义检索、RAG、AI 视频写入、Worker、重新索引、任务列表、记忆 CRUD / 回滚、可观测指标 / 审计 / 反馈），由 `main.py` 挂载。
- `main_ai.py`：兼容入口（导入统一 `main.app`，默认 8001 端口）。
- `db_setup_ai.sql`：AI 数据库升级脚本（幂等，SQL Server 2008+ 语法，已在 SQL Server 2019 Express 实测）。
- `test_ai_engine.py`：13 项离线单元测试（无需数据库、网络或 API Key）。
- `ai.html`：AI 实验室页面（语义检索与结果反馈、RAG 问答、任务队列 / Worker / 重索引、版本化记忆、可观测指标与审计）。

## 三、快速启动

1. **执行数据库脚本**（按顺序）：

   ```powershell
   sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i db_setup.sql -f 65001 -b
   sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i db_setup_ai.sql -f 65001 -b
   # 可选：补充本地示例视频
   sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i seed_data.sql -f 65001 -b
   ```

   `db_setup_ai.sql` 会为尚未生成向量的历史视频自动投递 `embed_video` 回填任务（已排队 / 已向量化的不会重复投递），不会删除或修改基础视频数据。

2. **安装依赖并启动**：

   ```powershell
   pip install -r requirements.txt
   python main.py
   ```

   打开 <http://127.0.0.1:8000/ai.html>（AI 实验室）。也可运行 `python main_ai.py` 在 8001 端口启动同一应用。

3. **生成首批向量**：点击 AI 实验室中的 **运行待处理任务**，或：

   ```powershell
   # API 方式
   Invoke-RestMethod -Method Post "http://127.0.0.1:8000/api/ai/worker/run?limit=50"
   # 命令行方式
   python in_db_worker.py
   ```

   之后即可进行语义检索。未运行 Worker 时，新视频仅能通过词法匹配被检索到。

4. **可选：接入真实 Embedding 模型**（不配置则使用内置离线向量）：

   ```powershell
   $env:EMBEDDING_API_BASE = "https://your-openai-compatible-endpoint/v1"
   $env:EMBEDDING_API_KEY  = "sk-..."
   $env:EMBEDDING_MODEL    = "text-embedding-3-small"
   # 重启服务后执行重新索引，再运行 Worker
   ```

## 四、AI 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/search/semantic?q=...&tag=...&limit=10&use_cache=true` | 混合语义检索，返回 `items / score_breakdown / matched_reason / trace_id / cache_hit` |
| POST | `/api/rag/ask` | 抽取式 RAG：`{question, top_k, tag?}`，返回带片段摘录与视频引用的答案 |
| POST | `/api/videos/ai` | 写入视频（可带 `transcript`），触发器入队；默认立即运行 Worker |
| POST | `/api/ai/worker/run?limit=20` | 手动消费待处理任务 |
| POST | `/api/ai/reindex?force=false&include_chunks=true` | 为缺失当前模型向量的视频 / 片段重新排队 |
| GET | `/api/ai/tasks?limit=30` | 最近任务及结果 / 错误 |
| POST | `/api/memories` | 写入记忆（同 key + scope + owner 自动递增版本、停用旧版本） |
| GET | `/api/memories?scope=&memory_key=&include_history=&limit=` | 查询活跃记忆 / 历史版本 |
| POST | `/api/memories/{memory_id}/rollback` | 回滚到指定历史版本（生成新活跃版本并写审计） |
| GET | `/api/observability/dashboard` | 指标总览、优化建议、当前模型 |
| GET | `/api/observability/audits?limit=30` | AI 审计日志 |
| POST | `/api/observability/feedback` | 提交 1–5 分结果反馈（≤2 分沉淀低分优化经验） |

## 五、关键优化与可靠性设计

相对最初的 `D:\Gemini\video-management-system-ai` 草案，合并进主项目时做了以下修复与增强：

1. **修复 SQL 升级脚本执行失败**：原 `agent_memory` 同时存在 `owner_user_id → user` 与 `source_video_id → video` 的 `ON DELETE SET NULL`，而 `video → user` 又是 `ON DELETE CASCADE`，触发 SQL Server “多重级联路径”错误（消息 1785）。现 `owner_user_id` 使用 `NO ACTION`，`source_video_id` 保留 `SET NULL`，视频删除可正常级联；脚本可幂等重复执行。
2. **SQL Server 兼容性**：将 `THROW` 替换为 `RAISERROR`，去掉 `THROW` 对 2012+ 的依赖；`sp_add_video_ai` 参数顺序调整为“必填在前、默认值在后”，避免 SQL Server 参数定义问题；`sp_save_agent_memory` 版本号查询加 `UPDLOCK, HOLDLOCK` 防止并发重复版本。
3. **Worker 并发与故障恢复**：`UPDATE ... OUTPUT` + `UPDLOCK/READPAST` 原子认领任务，避免多个 Worker 重复消费；超过 `AI_TASK_STALE_MINUTES`（默认 30 分钟）的 `running` 任务自动恢复为 `pending`；失败任务独立回滚并记录错误与重试次数。
4. **自动标签修复**：只记录真正新增的视频-标签关联；无建议时不写空资产；英文关键字按词边界匹配，避免 `email / detail` 中的 `ai` 误触发 `AI原生` 标签；`max_tags<=0` 返回空列表。
5. **缓存一致性**：缓存键加入模型名，避免切换 Embedding 模型后结果混用；视频新增 / 删除、Worker 回写（向量 / 自动标签 / 片段）后自动清空 `ai_mv_query_cache`；非法缓存 JSON 容错回退实时检索。
6. **RAG 可验证**：返回每条引用的视频标题、片段摘录、相关度、匹配原因与播放链接；明确为抽取式摘要（不调用生成式模型），避免无依据编造；`trace_id` 写入 `rag_ask` 审计。
7. **记忆回滚审计**：回滚会生成新版本、保留历史，并写入 `memory_rollback` 审计记录；`scope=user` 强制要求 `owner_user_id`；写入前校验用户与来源视频存在性。
8. **统一服务与页面**：AI 路由并入 `main.py` 统一应用，复用数据库错误处理、CORS、输入校验（`validators.py`）；新增 `ai.html` 把语义检索、反馈、RAG、任务队列、记忆版本与回滚、指标与审计全部可视化；原 3 个页面导航增加 AI 入口。
9. **测试补强**：`test_ai_engine.py` 由打印式脚本升级为 13 项 `unittest` 断言；集成阶段完成 API 46 项与浏览器端到端 27 项检查。

## 六、限制与演进路线

- **离线向量引擎不是神经网络模型**：它是确定性的字符 n-gram + 同义词扩展 + 哈希桶向量，适合零依赖教学演示与离线运行；真实语义效果请配置 OpenAI 兼容 Embedding 模型，并在切换后执行 `POST /api/ai/reindex?force=true` + Worker。
- **RAG 为抽取式**：当前答案由检索到的视频标题、标签、简介与字幕片段拼接而成，不生成未出现的内容；如需生成式答案，可在 `ai_routes.py` 的 `rag_ask` 中接入 LLM，并保留引用校验。
- **向量存储为 JSON 文本**：`video_embedding.vector_json` / `video_chunk.vector_json` 存放 JSON 浮点数组，检索在 Python 层计算余弦；适合中小数据量。向 SQL Server 2025 原生 `VECTOR(N)` + HNSW / DiskANN 索引迁移时，可将列替换为原生向量类型并把相似度计算下沉到数据库，上层 API 契约保持不变。该原生向量能力目前仅为路线图，未在本版本实现。
- **无鉴权**：当前为本地课程设计 / 演示系统，AI 管理接口（Worker、记忆写入、反馈）未加登录鉴权，公开部署前需增加认证与限流。
- **数据库版本**：基础脚本兼容 SQL Server 2008+；AI 升级脚本同样避免新语法，已在 SQL Server 2019 Express 实测。更早版本若缺少 `DATETIME2` / `MERGE` / XML 方法请升级数据库。

## 七、测试

```powershell
cd C:\Users\M\Desktop\video
python test_ai_engine.py      # 13 项离线单元测试
```

集成验证记录：`db_setup_ai.sql` 幂等执行成功；AI 后端集成检查 46 项全部通过；Playwright 浏览器端到端 27 项全部通过（AI 实验室 + 原有发现 / 播放 / 后台页面回归）。
