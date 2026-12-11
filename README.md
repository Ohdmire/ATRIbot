# ATRIbot

![status](https://kuma.atri1024.help/api/badge/3/status)
![uptime](https://kuma.atri1024.help/api/badge/3/uptime)

一个基于 FastAPI 与 MongoDB 的 **osu!** 查分、数据分析与图片渲染后端服务（主要面向 QQ 机器人前端调用）。

---

## 核心功能

- **玩家资料与成绩查询**：渲染个人 Profile（支持与昨日对比）、最近游玩（`pr` / `re` / `rctpp`）、24 小时 BP 分布（`tdba`）、Most Played 统计等。
- **群内排行与统计**：指定谱面群内排行榜（`brk` / `bd`）、最近游玩谱面群内排行（`brkpr`）、群 PP 排行与分布图（`grouppp` / `gpp`）、群活跃度、群同期（注册时间）、倒刷 PP 检测（`finddiff`）等。
- **年度总结**：个人年度 Pass 总结图与群年度总结图，配合定时预计算与 MongoDB 聚合管道加速。
- **奖牌（Medal）系统**：奖牌详情查询、关键词搜索、已解锁/未解锁奖牌统计与时间线渲染，数据持久化至 MongoDB。
- **谱面类型识别**：基于 ONNX 模型（`assets/models/model.onnx`）预测谱面类型及玩家 BP1-100 谱面构成。
- **PP 与排名工具**：`whatif`（PP 与 Rank 互算）、`addpp`、`choke`（BP 1-miss 还原）、`bpsim` / `avgpp` / `avgstar` / `avgpt` / `avgtth`（同分段数据对比）以及 Replay 相似度分析。
- **资讯与更新推送**：osu! 新闻机翻（DeepSeek）、游戏更新日志（Changelog）渲染与 osu!lazer 最新镜像获取。

---

## 技术栈

- **Web 框架**：FastAPI + Uvicorn（默认端口 `8008`）
- **数据库**：MongoDB（`pymongo`）
- **定时任务**：APScheduler（`AsyncIOScheduler`）
- **PP 计算**：`rosu_pp_py`（仓库 `wheels/` 目录内置 `cp312` 预编译 wheel）
- **渲染引擎**：WeasyPrint + pypdfium2 + Jinja2（HTML/CSS 转图片）、Matplotlib / Seaborn、Pillow、Inkscape
- **模型推理 / AI**：`onnxruntime`（谱面分类）、`openai` SDK（对接 DeepSeek 翻译）

---

## 项目结构

```text
ATRIbot/
├── main.py                 # FastAPI 入口、路由定义、生命周期与定时任务注册
├── ATRIproxy.py            # 业务逻辑聚合与异步任务调度代理层
├── utils.py                # 通用工具函数
├── log_config.ini          # 日志配置（输出至控制台与 ./logs/logfile.log）
├── requirements.txt        # Python 依赖列表
├── Dockerfile              # 基于 python:3.12-slim-bookworm 的镜像构建文件
├── docker-compose.yml      # App + MongoDB 编排配置
├── .env.example            # 环境变量示例
├── assets/                 # 静态资源（HTML 模板、SVG 面板、字体、奖牌/Mod 图标、ONNX 模型）
├── ATRIlib/                # 核心业务库
│   ├── API/                # 外部 API 客户端（osu! v2、Osekai/Custom、OSUdaily、GitHub、DeepSeek）
│   ├── Config/             # 环境变量与路径配置
│   ├── DB/                 # MongoDB 连接封装与聚合管道
│   ├── DRAW/               # 图片渲染模块（HTML/WeasyPrint、Matplotlib、SVG/Pillow）
│   ├── Manager/            # 用户、绑定、成绩、群组等数据管理器
│   ├── PP/                 # rosu-pp 计算封装
│   ├── TASKS/              # 后台任务定义
│   └── TOOLS/              # 下载、Replay 特征提取、Mod 倍率等工具
├── scripts/                # 运维与预计算脚本（年度索引构建、年度统计预计算）
├── wheels/                 # 预编译第三方 wheel（rosu_pp_py）
└── docs/                   # 详细文档（API 文档、架构与数据库说明）
```

---

## 快速开始

### 1. 配置环境变量

复制 `.env.example` 为 `.env` 并填写配置：

```bash
cp .env.example .env
```

| 变量名 | 必填 | 说明 |
| --- | --- | --- |
| `OSU_CLIENT_ID` | 是 | osu! OAuth2 应用 Client ID |
| `OSU_CLIENT_SECRET` | 是 | osu! OAuth2 应用 Client Secret |
| `MONGO_URI` | 是 | MongoDB 连接串，如 `mongodb://mongodb:27017/osu` |
| `DEEPSEEK_KEY` | 否 | DeepSeek API Key，用于新闻与 Changelog 翻译 |
| `OSU_TOKEN` | 否 | osu! 会话 Token，用于 Replay 下载与相似度分析 |
| `PPP_CLIENT_ID` / `PPP_CLIENT_SECRET` | 否 | 预留环境变量 |
| `DEBUG` | 否 | 是否开启调试模式（`true`/`false`，默认 `false`） |

> 如需自定义新闻翻译提示词，可在项目根目录放置 `translate_prompt.txt`。

### 2. Docker Compose 部署（推荐）

`docker-compose.yml` 已包含应用服务与 MongoDB（限制 WiredTiger 缓存为 `2GB` 以防止大聚合 OOM）：

```bash
docker compose up -d --build
```

服务启动后将监听宿主机的 `8008` 端口（`network_mode: host`），并自动挂载 `./logs`、`./assets`、`./data` 及字体目录。

### 3. 本地运行（Python 3.12）

1. **安装系统依赖**（Linux 需提供 WeasyPrint、Inkscape 与 CJK 字体支持）：
   参考 [Dockerfile](file:///home/xiaobing/文档/GitHub/ATRIbot/Dockerfile) 安装 `ffmpeg`、`inkscape`、`fonts-noto-cjk`、`libpango-1.0-0`、`libpangoft2-1.0-0`、`libharfbuzz-subset0` 等系统库。
2. **创建虚拟环境并安装依赖**：
   ```bash
   python3.12 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. **启动服务**：
   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8008
   ```
   或直接运行 `python main.py`（开启 `reload=True`）。

---

## 运维脚本

项目 `scripts/` 目录提供以下手动运维脚本：

- **构建年度总结索引**（建议首次部署或大库迁移后执行，幂等）：
  ```bash
  MONGO_URI='mongodb://127.0.0.1:27017/osu' .venv/bin/python scripts/build_yearly_indexes.py
  ```
- **手动预计算年度统计**（默认每日 `05:30` 由定时任务自动执行）：
  ```bash
  MONGO_URI='mongodb://127.0.0.1:27017/osu' .venv/bin/python scripts/precompute_yearly_stats.py --workers 2
  ```

---

## 进阶文档

- [HTTP API 接口文档](file:///home/xiaobing/文档/GitHub/ATRIbot/docs/api.md)：所有路由、请求体模型（`IName` / `ItemN`）及返回格式说明。
- [系统架构与模块说明](file:///home/xiaobing/文档/GitHub/ATRIbot/docs/architecture.md)：目录职责、MongoDB 集合、定时任务与渲染管线说明。

---

## 特别鸣谢

### 技术支持

- https://github.com/huhuibin147/interbotAPI

### 大土豪

- [Pouxba](https://osu.ppy.sh/users/16378561) 138元
