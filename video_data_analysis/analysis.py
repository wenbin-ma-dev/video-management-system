# -*- coding: utf-8 -*-
"""
映集 · 视频数据可视化分析（整合版）
====================================
从 SQL Server 视图 dbo.v_video_detail 读取视频数据，生成三张统计图表：
    1. chart1_user_upload.png       各用户上传视频数量（柱状图）
    2. chart2_tag_distribution.png  视频标签分布占比（饼图）
    3. chart3_duration_dist.png     视频时长分布（直方图 + 核密度曲线）

依赖安装：
    pip install -r requirements-analysis.txt
运行：
    python video_data_analysis\\analysis.py
数据库连接配置复用项目根目录的 database.py（环境变量 / 默认 localhost\\SQLEXPRESS、video_mgmt）。
"""

from pathlib import Path
import sys

import matplotlib

matplotlib.use("Agg")  # 无界面环境也能出图
import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns

# 复用 Web 端 / CLI 的数据库连接配置
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
from database import open_connection  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent / "analysis_output"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# 解决 Matplotlib 中文显示乱码的问题
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

# 设置 Seaborn 的绘图风格
sns.set_theme(style="whitegrid", font="Microsoft YaHei")

# ================= 1. 连接数据库提取数据 =================
print("正在从数据库提取数据（视图 v_video_detail）...")
conn = open_connection()
try:
    query = "SELECT video_id, 视频标题, 时长, 上传者, 标签列表 FROM dbo.v_video_detail"
    df = pd.read_sql(query, conn)
finally:
    conn.close()

if df.empty:
    print("视图 v_video_detail 中没有数据，请先执行 db_setup.sql / seed_data.sql 或添加视频。")
    raise SystemExit(0)

# ================= 2. 数据清洗 =================
df["时长_分钟"] = (pd.to_numeric(df["时长"], errors="coerce").fillna(0) / 60).round(1)

all_tags = []
for tags in df["标签列表"].dropna():
    all_tags.extend([t.strip() for t in str(tags).split(",") if t.strip()])
df_tags = pd.DataFrame(all_tags, columns=["标签"])

# ================= 3. 数据可视化 =================
print("正在生成图表...")

# 图表 1：各用户上传视频数量（柱状图）
plt.figure(figsize=(8, 5))
user_counts = df["上传者"].value_counts()
sns.barplot(x=user_counts.index, y=user_counts.values, hue=user_counts.index, palette="viridis", legend=False)
plt.title("各用户上传视频数量统计", fontsize=16)
plt.xlabel("上传者", fontsize=12)
plt.ylabel("视频数量 (个)", fontsize=12)
for i, v in enumerate(user_counts.values):
    plt.text(i, v + 0.1, str(v), ha="center", va="bottom")
plt.tight_layout()
plt.savefig(OUT_DIR / "chart1_user_upload.png", dpi=300)
plt.close()

# 图表 2：视频标签分布（饼图）
plt.figure(figsize=(6, 6))
if df_tags.empty:
    plt.text(0.5, 0.5, "暂无标签数据", ha="center", va="center", fontsize=16)

    plt.axis("off")
else:
    tag_counts = df_tags["标签"].value_counts()
    plt.pie(
        tag_counts.values,
        labels=tag_counts.index,
        autopct="%1.1f%%",
        startangle=140,
        colors=sns.color_palette("pastel"),
    )
plt.title("视频标签分布占比", fontsize=16)
plt.tight_layout()
plt.savefig(OUT_DIR / "chart2_tag_distribution.png", dpi=300)
plt.close()

# 图表 3：视频时长分布（直方图 + 核密度曲线）
plt.figure(figsize=(8, 5))
sns.histplot(df["时长_分钟"], bins=5, kde=True, color="skyblue")
plt.title("视频时长分布情况 (分钟)", fontsize=16)
plt.xlabel("时长 (分钟)", fontsize=12)
plt.ylabel("视频数量", fontsize=12)
plt.tight_layout()
plt.savefig(OUT_DIR / "chart3_duration_dist.png", dpi=300)
plt.close()

print("图表生成完毕！已保存到：%s" % OUT_DIR)
