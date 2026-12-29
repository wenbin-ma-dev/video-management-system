# 映集 · 视频数据管理系统（数据库课程设计 × Web × AI 增强版 v3.0）

本项目把《数据库原理与应用》课程设计的 **SQL Server + Python 视频数据管理系统**、**映集 Web 视频站** 与 **四维度 AI 原生升级方案** 合并为一套可直接运行的系统：

- **数据库**：`video_mgmt`，基础四表模型 `user / video / tag / video_tag` + 视图 / 索引 / 事务型存储过程；AI 升级脚本 `db_setup_ai.sql` 新增向量、任务队列、多模态资产、智能体记忆、审计与可观测对象（幂等、不破坏原有数据）；
- **Web 后端**：FastAPI（`main.py` + `ai_routes.py`）+ `database.py`，基础视频管理与 AI 能力在同一服务、同一端口提供，所有读写都走 SQL Server；
- **Web 前端**：原生 HTML / CSS / JS 四页站点（发现页 `index.html`、播放页 `player.html`、后台 `admin.html`、AI 实验室 `ai.html`），无需 Node 构建；
- **AI 能力**：SQL 词法 + 向量余弦 + 字幕片段向量 + RRF 混合语义检索、抽取式 RAG 问答、库内任务队列与 Worker、版本化智能体记忆、审计与自治优化面板；
- **命令行客户端**：`app.py`，与 Web 端共用同一个数据库和连接配置；
- **数据分析**：`video_data_analysis/analysis.py`，读取视图 `v_video_detail` 生成统计图表（可选，需要额外依赖）。

> GitHub 仓库：<https://github.com/wenbin-ma-dev/video-management-system>
>
> 合并前 `main.py` 访问的是并不存在的单表 `dbo.videos(id,title,url,tag)` 与 3 参数存储过程，而 `db_setup.sql` 建的是规范化四表模型，两者对不上。整合版已把后端、前端、CLI、README 全部统一到 **db_setup.sql 的四表模型** 上。

---

## 一、技术栈

| 层次 | 技术 |
| --- | --- |
| 数据库 | Microsoft SQL Server 2008+（已在 SQL Server 2019 Express 实测） |
| 数据库驱动 | pyodbc（自动探测 ODBC Driver 18 / 17 / 旧版驱动） |
| Web 后端 | Python 3.8+、FastAPI、uvicorn、Pydantic v2 |
| Web 前端 | 原生 HTML5 / CSS3 / JavaScript（Fetch API） |
| AI 增强 | 本地零依赖语义向量（字符 n-gram + 同义词扩展 + 哈希桶，128 维）、RRF 混合重排、抽取式 RAG、任务队列 Worker；可选 OpenAI 兼容 Embedding 接口（标准库 `urllib`） |
| 命令行 | Python 3、pyodbc |
| 数据分析（可选） | pandas、matplotlib、seaborn |

---

## 二、目录结构

```
video/
├─ main.py                    # FastAPI Web API（整合四表模型）
├─ ai_routes.py               # AI 增强路由（语义检索 / RAG / 任务队列 / 记忆 / 可观测）
├─ ai_engine.py               # 向量引擎（离线 / OpenAI 兼容）+ RRF 混合重排 + 自动标签规则
├─ in_db_worker.py            # AI 任务队列 Worker（原子认领 / 失败回滚 / 审计）
├─ main_ai.py                 # 兼容入口：python main_ai.py 或 uvicorn main_ai:app（默认 8001）
├─ validators.py              # 基础 API 与 AI API 共用的标签 / 播放地址校验
├─ database.py                # 数据库连接公共模块（main.py 与 app.py 共用）
├─ app.py                     # 命令行客户端（查看 / 上传 / 统计）
├─ index.html                 # 发现页：搜索、标签筛选、加载更多
├─ player.html                # 播放页：视频播放 + 多标签 + 简介 + 上传者/时长/时间
├─ admin.html                 # 内容控制台：添加（多标签/上传者/时长/简介）、列表、删除
├─ ai.html                    # AI 实验室：语义检索、RAG、任务队列、记忆、审计与指标
├─ db_setup.sql               # 数据库安装/升级脚本（幂等，不删除已有数据）
├─ db_setup_ai.sql            # AI 增强数据库对象升级脚本（幂等，在 db_setup.sql 之后执行）
├─ seed_data.sql              # 可选的示例视频数据（按标题幂等补充 2 条本地示例视频）
├─ README_AI.md               # AI 增强方案详解（设计、接口、限制与演进路线）
├─ test_ai_engine.py          # AI 引擎离线单元测试（13 项，无需数据库 / 网络）
├─ requirements.txt           # Web 端核心依赖
├─ requirements-analysis.txt  # 数据分析脚本可选依赖
├─ start.bat                  # Windows 一键启动（已在运行则打开浏览器，否则 python main.py）
├─ videos/                    # 本地示例视频（/videos 静态目录）
│   ├─ sample_big_buck_bunny.mp4
│   └─ sample_flower.mp4
├─ screenshots/               # 运行截图（index.png / admin.png / player.png / ai.png）
├─ video_data_analysis/       # 数据分析脚本与输出图表
├─ _original_backup/          # 本地备份（不纳入 Git）
└─ video_project/             # 本地课程设计原始资料（不纳入 Git）
```

---

## 三、数据库设计（db_setup.sql）

### 3.1 四张核心表

| 表 | 说明 | 关键约束 |
| --- | --- | --- |
| `dbo.[user]` | 用户（上传者） | `user_id` 主键；`username` 唯一；`role CHECK IN (student, teacher, admin)` |
| `dbo.video` | 视频 | `video_id` 主键；`title` 非空；`file_path` 保存播放地址；`duration` 秒；`uploader_id` 外键 → `user`，`ON DELETE CASCADE` |
| `dbo.tag` | 标签 | `tag_id` 主键；`tag_name` 唯一 |
| `dbo.video_tag` | 视频-标签多对多桥接 | 联合主键 `(video_id, tag_id)` 天然防重复打标；两个外键均 `ON DELETE CASCADE` |

### 3.2 视图 `dbo.v_video_detail`

使用 `STUFF + FOR XML PATH` 将一条视频的多个标签拼接成一行字符串，供命令行客户端与数据分析脚本直接查询：

```sql
SELECT video_id, 视频标题, 时长, 上传者, 标签列表 FROM dbo.v_video_detail;
```

### 3.3 索引

- `idx_video_upload_time`：`video(upload_time DESC)`，优化按上传时间倒序的列表查询；
- `idx_video_tag_tagid`：`video_tag(tag_id)`，优化按标签反查视频。

### 3.4 存储过程

| 存储过程 | 参数 | 用途 |
| --- | --- | --- |
| `dbo.sp_add_video` | `@title, @file_path, @duration, @uploader_id, @tag_id` | 原课程设计的单标签版本，保留原签名向后兼容 |
| `dbo.sp_add_video_web` | `@title, @file_path, @description, @duration, @uploader_id, @tags` | 整合版新增：`@tags` 为逗号/顿号/分号分隔的标签名，不存在自动创建、重复自动跳过；视频、标签、关联在同一事务中写入，任一失败整体回滚；返回新 `video_id` |

Web API 的 `POST /api/videos` 与命令行客户端都调用 `sp_add_video_web`。

> `db_setup.sql` 是幂等的：可对已有 `video_mgmt` 数据库重复执行，只会补齐缺失的表/索引/视图/存储过程，不会删除或清空任何已有数据。若 `[user]` 或 `tag` 表为空，会自动写入基础数据（管理员/张老师/同学甲；教学/实验/讲座/代码演示/校园生活）。

### 3.5 AI 增强数据库对象（db_setup_ai.sql）

| 对象 | 说明 |
| --- | --- |
| `dbo.video_embedding` | 视频级向量（`vector_json` JSON 浮点数组、模型名、维度、内容哈希），`(video_id, model_name)` 唯一，随视频级联删除 |
| `dbo.video_chunk` | 字幕 / 转录片段文本与片段向量，`(video_id, chunk_index)` 唯一 |
| `dbo.ai_model_registry` | 模型注册表（内置 `local-semantic-v1`，可登记外部 Embedding 模型） |
| `dbo.ai_task_queue` | 库内 AI 任务队列（`embed_video / auto_tag / embed_chunks / summarize`，`pending/running/succeeded/failed`） |
| `dbo.video_multimodal_asset` | 多模态 / 半结构化资产（关键帧、OCR、摘要、自动标签等） |
| `dbo.agent_memory` | 智能体记忆：`memory_key + scope + owner` 版本链，`version / is_active / parent_memory_id`，可回滚 |
| `dbo.ai_audit_log` | 全链路审计（语义检索、RAG、Worker、记忆保存/回滚、反馈评分） |
| `dbo.ai_mv_query_cache` | 语义查询结果缓存（10 分钟 TTL；视频增删、Worker 回写后自动清空） |
| `dbo.ai_optimization_experience` | 低分反馈 / 慢查询自动沉淀的优化经验（自治待办） |
| `dbo.tr_video_ai_enqueue` | 触发器：`video` 新增或标题/简介变化时自动投递 `embed_video`（新增时额外投递 `auto_tag`）任务 |
| `dbo.sp_add_video_ai` | 写入视频 + 多标签 + 可选字幕片段，并由触发器入队；返回新视频 ID 与排队任务 ID |
| `dbo.sp_save_agent_memory` | 记忆写入：版本号递增、旧版本自动停用、保留父链与历史 |
| `dbo.v_video_ai_catalog` / `dbo.v_ai_observability_dashboard` | AI 全景视图 / 可观测指标总览视图 |

`db_setup_ai.sql` 使用 `DATETIME2`、`TRY/CATCH`、`RAISERROR` 等 SQL Server 2008+ 语法（不依赖 `THROW` / `STRING_SPLIT`），已在 SQL Server 2019 Express 实测；脚本幂等，可对已有库重复执行。脚本末尾会为尚未生成向量的历史视频自动投递 `embed_video` 回填任务（已排队或已向量化的不会重复投递）。

---

## 四、快速开始

### 4.1 准备数据库

确认 SQL Server 服务已启动（例如 SQL Express 服务名 `MSSQL$SQLEXPRESS`），然后在本目录执行：

```powershell
# Windows 身份认证；默认实例为 localhost\SQLEXPRESS
sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i db_setup.sql -f 65001 -b

# AI 增强对象（语义检索 / 任务队列 / 记忆 / 可观测）；必须在 db_setup.sql 之后执行
sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i db_setup_ai.sql -f 65001 -b

# 可选：补充 2 条本地示例视频（按标题去重，不会改动或删除已有视频）
sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i seed_data.sql -f 65001 -b
```

如果使用 SQL 登录，把 `-E` 换成 `-U sa -P 你的密码`。`-f 65001` 表示按 UTF-8 读取脚本，避免中文乱码。

`db_setup.sql` 默认使用 `localhost\SQLEXPRESS` 与数据库 `video_mgmt`；如实例名不同，请修改上面的 `-S` 参数，并相应设置下面 4.3 的 `DB_SERVER`。

> 首次升级到 v3.0 后：`db_setup_ai.sql` 会为历史视频投递回填任务；启动服务后到「AI 实验室」点击 **运行待处理任务**（或调用 `POST /api/ai/worker/run`）生成向量与自动标签，语义检索即可覆盖全部视频。不执行 AI 脚本时，基础视频管理接口仍可正常使用。

### 4.2 安装 Python 依赖

```powershell
cd C:\Users\M\Desktop\video
pip install -r requirements.txt
```

### 4.3 启动 Web 服务

连接配置有默认值（`DB_SERVER=localhost\SQLEXPRESS`、`DB_NAME=video_mgmt`，未设置 `DB_USER` 时走 Windows 集成认证），本机可直接：

```powershell
python main.py
# 或：uvicorn main:app --host 127.0.0.1 --port 8000
```

Windows 下也可以直接双击 `start.bat`：若检测到本系统已在 8000 端口运行，会自动打开浏览器而不重复启动；否则在本窗口启动服务（按 Ctrl+C 停止）。

需要连接其他实例 / SQL 登录时（PowerShell 示例）：

```powershell
$env:DB_SERVER="localhost\SQLEXPRESS"
$env:DB_NAME="video_mgmt"
# $env:DB_USER="sa"; $env:DB_PASSWORD="your-password"
python main.py
```

启动后访问：

| 地址 | 页面 |
| --- | --- |
| http://127.0.0.1:8000/ | 发现页（搜索 / 标签筛选 / 视频卡片） |
| http://127.0.0.1:8000/player.html?id=1 | 播放页 |
| http://127.0.0.1:8000/admin.html | 内容控制台（添加 / 删除） |
| http://127.0.0.1:8000/ai.html | AI 实验室（语义检索 / RAG / 任务队列 / 记忆 / 可观测） |
| http://127.0.0.1:8000/docs | FastAPI 自动生成的交互式 API 文档 |

兼容入口：`python main_ai.py` 或 `uvicorn main_ai:app` 会以 8001 端口（可用 `AI_PORT` 修改）启动同一套统一应用，便于与原 8000 实例并存。

### 界面预览

发现页：

![发现页](screenshots/index.png)

内容控制台：

![内容控制台](screenshots/admin.png)

播放页：

![播放页](screenshots/player.png)

AI 实验室：

![AI 实验室](screenshots/ai.png)

### 4.4 环境变量一览

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DB_SERVER` | `localhost\SQLEXPRESS` | SQL Server 地址/实例 |
| `DB_NAME` | `video_mgmt` | 数据库名 |
| `DB_USER` / `DB_PASSWORD` | 空 | SQL 登录；不填则使用 Windows 集成认证 |
| `DB_TRUSTED_CONNECTION` | 未设置 `DB_USER` 时为 `yes` | `yes/no` |
| `DB_DRIVER` | 自动探测 | 显式指定 ODBC 驱动名 |
| `DB_ENCRYPT` | `yes` | `yes/no`；旧版 SQL Server 2008 连不上时可设为 `no` |
| `DB_TRUST_SERVER_CERTIFICATE` | `yes` | 本机自签名证书开发环境 |
| `DB_CONNECT_TIMEOUT` | `5` | 登录超时秒数 |
| `DB_QUERY_TIMEOUT` | `30` | 查询超时秒数 |
| `HOST` / `PORT` | `0.0.0.0` / `8000` | `python main.py` 的监听地址和端口 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `AI_PORT` | `8001` | `python main_ai.py` / `uvicorn main_ai:app` 兼容入口端口 |
| `LOCAL_EMBEDDING_DIM` | `128` | 本地离线向量维度（8–4096） |
| `EMBEDDING_API_BASE` / `EMBEDDING_API_KEY` / `EMBEDDING_MODEL` | 空 | 配置后改用任意 OpenAI 兼容 `/embeddings` 接口；`api_key` 可空（本地 Ollama / vLLM 等） |
| `EMBEDDING_TIMEOUT` | `15` | 外部 Embedding 请求超时（秒） |
| `AI_TASK_STALE_MINUTES` | `30` | Worker 自动恢复卡死在 `running` 的任务阈值（分钟，0 表示关闭） |

---

## 五、Web API 一览

所有接口返回 JSON；写操作通过参数占位符绑定，不拼接 SQL 值。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查（`SELECT 1`） |
| GET | `/api/videos?offset=0&limit=20&tag=教学&keyword=SQL` | 分页列表，支持标签精确筛选 + 标题/简介/上传者模糊搜索 |
| GET | `/api/videos/{id}` | 单个视频详情 |
| POST | `/api/videos` | 新增视频（调用 `sp_add_video_web`） |
| DELETE | `/api/videos/{id}` | 删除视频（`video_tag` 级联删除） |
| GET | `/api/tags` | `tag` 表全部标签 |
| GET | `/api/users` | 全部用户（后台“上传者”下拉框） |
| GET | `/api/stats` | 概览：视频数、标签数、用户数、总时长、按标签/上传者分布 |

**列表 / 详情返回的视频对象**：

```json
{
  "id": 1,
  "title": "示例影片：Flower（花朵延时）",
  "url": "/videos/sample_flower.mp4",
  "description": "本地示例视频……",
  "duration": 5,
  "uploader_id": 2,
  "uploader": "张老师",
  "upload_time": "2026-12-26 03:10:00",
  "tag": "实验, 教学"
}
```

**POST /api/videos 请求体**（`tag`、`description`、`duration`、`uploader_id` 均可选）：

```json
{
  "title": "FastAPI 入门教程",
  "url": "https://example.com/video/123.mp4",
  "tag": "教学,代码演示",
  "description": "第一讲：环境搭建与第一个接口",
  "duration": 125,
  "uploader_id": 1
}
```

- `url`：`http(s)://` 地址，或以单个 `/` 开头的站内地址（如 `/videos/sample_flower.mp4`）；
- `tag`：逗号/顿号/分号分隔的标签名，单个标签 ≤ 50 字符、最多 20 个，不存在的标签自动创建；
- `duration`：0–864000 的整数（秒），默认 0；
- `uploader_id`：不传时默认取 `admin` 角色的第一个用户。

PowerShell 调用示例：

```powershell
$body = @{
  title = "示例：接口上传"
  url   = "/videos/sample_flower.mp4"
  tag   = "教学,代码演示"
  duration = 5
  description = "通过 API 添加"
  uploader_id = 3
} | ConvertTo-Json -Compress
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/videos -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
```

### AI 增强接口（与基础接口同端口、同应用）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/search/semantic?q=SQL Server 查询&tag=教学&limit=10&use_cache=true` | SQL 词法 + 向量 + 片段 + RRF 混合检索；返回 `score / score_breakdown / matched_reason / trace_id / cache_hit` |
| POST | `/api/rag/ask` | 抽取式 RAG 问答：`{question, top_k=3, tag?}`；答案带片段摘录、引用视频链接与 `trace_id` |
| POST | `/api/videos/ai` | 写入视频（可带 `transcript` 字幕片段），调用 `sp_add_video_ai`，默认立即运行 Worker；`run_worker_now=false` 可只入队 |
| POST | `/api/ai/worker/run?limit=20` | 手动消费 `ai_task_queue`（原子认领、失败回滚、审计） |
| POST | `/api/ai/reindex?force=false&include_chunks=true` | 为缺失当前模型向量 / 片段向量的视频重新排队；切换 Embedding 模型后调用 |
| GET | `/api/ai/tasks?limit=30` | 查看最近 AI 任务及结果 / 错误 |
| POST | `/api/memories` | 写入智能体记忆：`{memory_key, scope, owner_user_id?, memory_type, content, metadata?, source_video_id?}`；`scope=user` 必须带 `owner_user_id` |
| GET | `/api/memories?memory_key=...&scope=...&include_history=false&limit=100` | 查询活跃记忆或完整历史版本 |
| POST | `/api/memories/{memory_id}/rollback` | 回滚到指定历史版本：生成新的活跃版本，旧版本保留，并写审计日志 |
| GET | `/api/observability/dashboard` | 指标总览（向量覆盖、记忆、任务、缓存命中率、平均延迟、优化建议、当前模型） |
| GET | `/api/observability/audits?limit=30` | 最近 AI 审计日志 |
| POST | `/api/observability/feedback` | 提交 1–5 分反馈：`{trace_id, score, comment?}`；≤2 分自动沉淀低分优化经验 |

语义检索示例：

```powershell
Invoke-RestMethod "http://127.0.0.1:8000/api/search/semantic?q=SQL%20Server%20%E6%9F%A5%E8%AF%A2&limit=5"
```

> AI 检索的可解释字段：`score_breakdown.vector`（向量余弦）、`lexical`（标题/标签/简介词法）、`chunk`（字幕片段向量）、`rrf`（倒数排名融合）。离线向量引擎是字符 n-gram + 同义词扩展 + 哈希桶的轻量确定性向量，适合教学演示与离线运行；接入真实 Embedding 模型后语义效果更佳。

---

## 六、命令行客户端（app.py）

```powershell
python app.py
```

菜单：

1. **查看所有视频**：查询视图 `dbo.v_video_detail`，打印 ID / 标题 / 时长 / 上传者 / 标签；
2. **上传新视频**：依次输入标题、播放地址、时长（秒）、简介、上传者 ID、标签（可填标签 ID 如 `1,4`，也可直接输入新标签名），调用 `sp_add_video_web` 测试事务与多标签写入；
3. **数据统计**：按上传者、按标签聚合统计；
0. 退出。

命令行客户端与 Web 端使用同一套环境变量与默认连接（见 `database.py`）。

批处理 / 守护方式消费 AI 任务队列：

```powershell
python in_db_worker.py
```

---

## 七、数据分析（可选）

`video_data_analysis/analysis.py` 从 `v_video_detail` 视图读取数据，生成三张图：

1. 各用户上传视频数量（柱状图）；
2. 视频标签分布（饼图）；
3. 视频时长分布（直方图 + 核密度曲线）。

运行：

```powershell
pip install -r requirements-analysis.txt
python video_data_analysis\analysis.py
```

若默认源下载慢，可改用镜像：`pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements-analysis.txt`。

脚本已适配 `database.py` 的连接配置，并把图表保存到 `video_data_analysis/analysis_output/`（已实际运行生成 `chart1_user_upload.png`、`chart2_tag_distribution.png`、`chart3_duration_dist.png`）。

---

## 八、自动化测试

```powershell
cd C:\Users\M\Desktop\video
python test_ai_engine.py
```

- 13 项离线单元测试：本地向量维度 / 归一化 / 确定性、余弦相似度边界、同义词语义排序、非法 `vector_json` 容错、词法命中、自动标签规则（含 `ai` 词边界，避免误伤 email / detail）与 `max_tags`。
- v3.0 集成验证：`db_setup.sql` / `db_setup_ai.sql` 幂等升级通过；AI 后端集成检查 46 项全部通过（回填与 Worker、语义检索与缓存、反馈与审计、RAG 引用、记忆版本链与回滚、AI 视频 + 字幕片段向量、级联删除与缓存失效、基础接口回归）；Playwright 真实浏览器端到端检查 27 项全部通过（AI 实验室 + 原有页面回归）。

---

## 九、本次合并说明

| 原文件 | 合并后的处理 |
| --- | --- |
| `Temp\README.md` | 扩展为本 README：补充四表模型、存储过程、API、Web 页面、CLI、数据分析与排错说明 |
| `Temp\app.py` | 重写为 `app.py`：共用 `database.py`，新增多标签上传（`sp_add_video_web`）、上传者选择、数据统计菜单 |
| `Temp\db_setup.sql` | 扩展为幂等安装/升级脚本：保留四表、索引、视图与 `sp_add_video`，新增 `sp_add_video_web` 与空库基础数据 |
| `Desktop\video\main.py` | 重写为访问四表模型：列表改用 `ROW_NUMBER()` 分页 + `EXISTS` 标签筛选 + 视图同款标签拼接；新增 `/api/users`、`/api/stats`；静态资源只暴露三个页面与 `/videos` |
| `Desktop\video\admin.html` | 表单新增时长、上传者、简介；列表新增上传者列与时长显示；支持站内地址 |
| `Desktop\video\player.html` | 支持多标签展示、简介、上传者、时长、上传时间；支持 `/videos/...` 本地地址播放 |
| 新增 `index.html` | 原项目缺少首页，现补齐“发现”页（搜索、标签筛选、分页加载、空/错状态） |
| `Gemini\...\ai_engine.py` | 优化后合并：同义词 / 自动标签英文关键字按词边界匹配；环境参数健壮性；外部 Embedding 返回值校验 |
| `Gemini\...\db_setup_ai.sql` | 优化后合并：修复 `agent_memory` 多重级联路径（FK 冲突）；存储过程参数顺序合法化；`THROW` 改为 `RAISERROR` 以兼容 SQL Server 2008+；记忆版本写入加 `UPDLOCK/HOLDLOCK`；新增历史视频向量回填任务 |
| `Gemini\...\in_db_worker.py` | 优化后合并：`UPDATE ... OUTPUT` 原子认领任务；恢复僵死 `running` 任务；失败任务独立回滚；仅记录真正新增的自动标签；回写后清空语义缓存 |
| `Gemini\...\main_ai.py` | 拆分为 `ai_routes.py`（路由实现）并并入 `main.py` 的统一应用；`main_ai.py` 保留为兼容入口（默认 8001） |
| `Gemini\...\test_ai_engine.py` | 由打印式脚本升级为 13 项 `unittest` 断言测试 |
| `Gemini\...\README_AI.md` | 重写为 v3.0 统一架构说明（四维度设计、接口、启动、限制与路线图） |
| 新增 `ai.html` 与导航 | AI 实验室：语义检索 + 反馈、RAG、任务队列 / Worker / 重索引、记忆版本与回滚、指标 / 优化建议 / 审计；发现 / 播放 / 后台导航增加 AI 入口 |
| 新增 `validators.py` | 基础 API 与 AI API 共享标签 / 播放地址校验规则 |
| `video_project/`、`_original_backup/` | 原始课程资料与合并前文件在本地原样保留，并已加入 `.gitignore`（不随公开仓库发布） |

### 示例视频来源

- `videos/sample_big_buck_bunny.mp4`：Big Buck Bunny（片段），© Blender Foundation，CC BY 3.0，来源 w3schools 示例资源；
- `videos/sample_flower.mp4`：Flower，CC0，来源 MDN 示例资源。

---

## 十、常见问题

| 现象 | 处理 |
| --- | --- |
| 页面提示“数据库连接失败”/ 500 | 确认 SQL Server 服务已启动；`sqlcmd -S "localhost\SQLEXPRESS" -E -Q "SELECT @@VERSION"` 能连通；必要时设置 `DB_SERVER` 为你的实例名 |
| 报错“表/视图/存储过程不存在” | 对 `video_mgmt` 重新执行 `db_setup.sql`（幂等，不删数据） |
| 中文乱码 | 用 `sqlcmd ... -f 65001` 执行 SQL 文件；文件为 UTF-8 编码 |
| 找不到 ODBC 驱动 | 安装 “ODBC Driver 17/18 for SQL Server”，注意 Python 与驱动位数一致（64 位） |
| 旧版 SQL Server 2008 连接被 TLS 拒绝 | 设置 `$env:DB_ENCRYPT="no"` 后重试 |
| 旧视频（`/videos/db_01.mp4` 等）无法播放 | 这些是课程设计原始记录，对应文件不存在；可把真实文件放入 `videos/` 目录，或在后台重新添加带有效地址的视频 |
| 端口被占用 | `$env:PORT="8010"; python main.py`，或 `uvicorn main:app --port 8010` |
| AI 接口报“Invalid object name / 表不存在” | 对 `video_mgmt` 执行 `db_setup_ai.sql`（幂等），再重启 `main.py` |
| 语义检索结果缺少新视频 / 覆盖率为 0 | 到 AI 实验室点“运行待处理任务”，或调用 `POST /api/ai/worker/run`；也可用 `python in_db_worker.py` 批处理 |
| 切换了 Embedding 模型后老视频没有向量 | 调用 `POST /api/ai/reindex?force=true` 后用 Worker 处理；缓存键已包含模型名，不会混用不同模型结果 |
| AI 任务卡在 running | Worker 下次运行会自动恢复超过 `AI_TASK_STALE_MINUTES`（默认 30 分钟）的僵死任务，也可设为 0 关闭 |
