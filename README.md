# 映集 · 视频数据管理系统（数据库课程设计 × Web 整合版）

本项目把《数据库原理与应用》课程设计的 **SQL Server + Python 视频数据管理系统** 与 **映集 Web 视频站** 合并为一套可直接运行的系统：

- **数据库**：`video_mgmt`，采用 `user / video / tag / video_tag` 四表模型，含视图、索引、两个事务型存储过程；
- **Web 后端**：FastAPI（`main.py`）+ `database.py`，所有数据读写都走 SQL Server；
- **Web 前端**：原生 HTML / CSS / JS 三页站点（发现页 `index.html`、播放页 `player.html`、后台 `admin.html`），无需 Node 构建；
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
| 命令行 | Python 3、pyodbc |
| 数据分析（可选） | pandas、matplotlib、seaborn |

---

## 二、目录结构

```
video/
├─ main.py                    # FastAPI Web API（整合四表模型）
├─ database.py                # 数据库连接公共模块（main.py 与 app.py 共用）
├─ app.py                     # 命令行客户端（查看 / 上传 / 统计）
├─ index.html                 # 发现页：搜索、标签筛选、加载更多
├─ player.html                # 播放页：视频播放 + 多标签 + 简介 + 上传者/时长/时间
├─ admin.html                 # 内容控制台：添加（多标签/上传者/时长/简介）、列表、删除
├─ db_setup.sql               # 数据库安装/升级脚本（幂等，不删除已有数据）
├─ seed_data.sql              # 可选的示例视频数据（按标题幂等补充 2 条本地示例视频）
├─ requirements.txt           # Web 端核心依赖
├─ requirements-analysis.txt  # 数据分析脚本可选依赖
├─ start.bat                  # Windows 一键启动（已在运行则打开浏览器，否则 python main.py）
├─ videos/                    # 本地示例视频（/videos 静态目录）
│   ├─ sample_big_buck_bunny.mp4
│   └─ sample_flower.mp4
├─ screenshots/               # 运行截图（index.png / admin.png / player.png）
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

---

## 四、快速开始

### 4.1 准备数据库

确认 SQL Server 服务已启动（例如 SQL Express 服务名 `MSSQL$SQLEXPRESS`），然后在本目录执行：

```powershell
# Windows 身份认证；默认实例为 localhost\SQLEXPRESS
sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i db_setup.sql -f 65001 -b

# 可选：补充 2 条本地示例视频（按标题去重，不会改动或删除已有视频）
sqlcmd -S "localhost\SQLEXPRESS" -E -d master -i seed_data.sql -f 65001 -b
```

如果使用 SQL 登录，把 `-E` 换成 `-U sa -P 你的密码`。`-f 65001` 表示按 UTF-8 读取脚本，避免中文乱码。

`db_setup.sql` 默认使用 `localhost\SQLEXPRESS` 与数据库 `video_mgmt`；如实例名不同，请修改上面的 `-S` 参数，并相应设置下面 4.3 的 `DB_SERVER`。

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
| http://127.0.0.1:8000/docs | FastAPI 自动生成的交互式 API 文档 |

### 界面预览

发现页：

![发现页](screenshots/index.png)

内容控制台：

![内容控制台](screenshots/admin.png)

播放页：

![播放页](screenshots/player.png)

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

## 八、本次合并说明

| 原文件 | 合并后的处理 |
| --- | --- |
| `Temp\README.md` | 扩展为本 README：补充四表模型、存储过程、API、Web 页面、CLI、数据分析与排错说明 |
| `Temp\app.py` | 重写为 `app.py`：共用 `database.py`，新增多标签上传（`sp_add_video_web`）、上传者选择、数据统计菜单 |
| `Temp\db_setup.sql` | 扩展为幂等安装/升级脚本：保留四表、索引、视图与 `sp_add_video`，新增 `sp_add_video_web` 与空库基础数据 |
| `Desktop\video\main.py` | 重写为访问四表模型：列表改用 `ROW_NUMBER()` 分页 + `EXISTS` 标签筛选 + 视图同款标签拼接；新增 `/api/users`、`/api/stats`；静态资源只暴露三个页面与 `/videos` |
| `Desktop\video\admin.html` | 表单新增时长、上传者、简介；列表新增上传者列与时长显示；支持站内地址 |
| `Desktop\video\player.html` | 支持多标签展示、简介、上传者、时长、上传时间；支持 `/videos/...` 本地地址播放 |
| 新增 `index.html` | 原项目缺少首页，现补齐“发现”页（搜索、标签筛选、分页加载、空/错状态） |
| `video_project/`、`_original_backup/` | 原始课程资料与合并前文件在本地原样保留，并已加入 `.gitignore`（不随公开仓库发布） |

### 示例视频来源

- `videos/sample_big_buck_bunny.mp4`：Big Buck Bunny（片段），© Blender Foundation，CC BY 3.0，来源 w3schools 示例资源；
- `videos/sample_flower.mp4`：Flower，CC0，来源 MDN 示例资源。

---

## 九、常见问题

| 现象 | 处理 |
| --- | --- |
| 页面提示“数据库连接失败”/ 500 | 确认 SQL Server 服务已启动；`sqlcmd -S "localhost\SQLEXPRESS" -E -Q "SELECT @@VERSION"` 能连通；必要时设置 `DB_SERVER` 为你的实例名 |
| 报错“表/视图/存储过程不存在” | 对 `video_mgmt` 重新执行 `db_setup.sql`（幂等，不删数据） |
| 中文乱码 | 用 `sqlcmd ... -f 65001` 执行 SQL 文件；文件为 UTF-8 编码 |
| 找不到 ODBC 驱动 | 安装 “ODBC Driver 17/18 for SQL Server”，注意 Python 与驱动位数一致（64 位） |
| 旧版 SQL Server 2008 连接被 TLS 拒绝 | 设置 `$env:DB_ENCRYPT="no"` 后重试 |
| 旧视频（`/videos/db_01.mp4` 等）无法播放 | 这些是课程设计原始记录，对应文件不存在；可把真实文件放入 `videos/` 目录，或在后台重新添加带有效地址的视频 |
| 端口被占用 | `$env:PORT="8010"; python main.py`，或 `uvicorn main:app --port 8010` |
