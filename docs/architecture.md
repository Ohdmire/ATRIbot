# 系统架构与模块说明

## 总体分层

ATRIbot 采用「HTTP 路由层 → 代理编排层 → 核心业务库」的三层结构：

1. **路由与生命周期层（[main.py](file:///home/xiaobing/文档/GitHub/ATRIbot/main.py)）**：
   - 定义 FastAPI 应用、`IName` / `ItemN` 请求校验模型、HTTP 日志中间件与全局异常处理器（`ValueError` -> `400`，其余异常 -> `500`）。
   - 在 `app_lifespan` 中初始化运行目录并启动 `AsyncIOScheduler` 定时任务。
   - 对高内存/高耗时渲染接口（`/qq/changelog/draw`、`/qq/yearly`、`/qq/yearly/refresh`、`/qq/yearly/group`）使用 `asyncio.Semaphore(1)` 串行保护，防止并发渲染导致内存峰值过高。
2. **代理编排层（[ATRIproxy.py](file:///home/xiaobing/文档/GitHub/ATRIbot/ATRIproxy.py)）**：
   - 衔接 HTTP 参数与底层业务模块，负责参数解析、用户绑定校验、缓存检查及返回结果（`BytesIO` 图片流或文本字符串）的统一封装。
3. **核心业务库（`ATRIlib/`）**：
   - 按职责拆分为 API 客户端、配置、数据库管道、图片渲染、数据管理器、PP 计算、定时任务与通用工具。

---

## `ATRIlib/` 子模块职责

| 目录 / 模块 | 职责说明 |
| --- | --- |
| `ATRIlib/Config/` | 加载 `.env` 环境变量（[config.py](file:///home/xiaobing/文档/GitHub/ATRIbot/ATRIlib/Config/config.py)）及静态模板/缓存路径（[path_config.py](file:///home/xiaobing/文档/GitHub/ATRIbot/ATRIlib/Config/path_config.py)） |
| `ATRIlib/API/` | 外部服务对接：`rate_limiter.py`（全局 60 req/min 滚动窗口 + 令牌桶 + 429 冷却 + 优先级抢占）、`PPYapiv2.py`（统一 osu! API v2 客户端、持久 Session、单飞 Token 刷新与自动重试）、`deepseek.py`（新闻/日志翻译）、`OSUdaily.py`、`github.py`、`Customapi.py`（Osekai 等） |
| `ATRIlib/DB/` | MongoDB 封装（[Mongodb.py](file:///home/xiaobing/文档/GitHub/ATRIbot/ATRIlib/DB/Mongodb.py)）及各类聚合管道（`pipeline_yearly.py`、`pipeline_daily.py`、`pipeline_grouppp.py`、`pipeline_medal.py` 等） |
| `ATRIlib/DRAW/` | 图片渲染模块：HTML 渲染器（[html_renderer.py](file:///home/xiaobing/文档/GitHub/ATRIbot/ATRIlib/DRAW/html_renderer.py)）、主题配置及各功能画图实现 |
| `ATRIlib/Manager/` | 数据读写管理器：`UserManager`、`BindManager`、`ScoreManager`、`GroupManager`、`MostplayedManager`、`BeatmapTypeManager` |
| `ATRIlib/PP/` | 基于 `rosu_pp_py` 的本地 PP 与星数计算（`Rosu.py`） |
| `ATRIlib/TASKS/` | 定时后台同步任务（`Jobs.py`） |
| `ATRIlib/TOOLS/` | 下载器（`Download.py`）、Replay 特征提取（`ReplayFeature.py`）、Mod 倍率（`osu_mod_multiplier.py`）与通用工具 |
| `ATRIlib/*.py` | 顶层业务功能模块（`profile.py`、`score.py`、`medal.py`、`tdba.py`、`choke.py`、`whatif.py`、`addpp.py`、`beatmaptype.py`、`lazerupdate.py`、`changelog.py` 等） |

---

## MongoDB 集合说明

所有集合在 [Mongodb.py](file:///home/xiaobing/文档/GitHub/ATRIbot/ATRIlib/DB/Mongodb.py) 中通过全局实例初始化：

| 变量名 | 集合名 | 用途 |
| --- | --- | --- |
| `db_user` | `user` | osu! 玩家基础资料与统计快照 |
| `db_bind` | `bind` | QQ 号与 osu! `user_id` 绑定关系 |
| `db_score` | `score` | 玩家 Pass 成绩记录（用于年度总结、排行榜等） |
| `db_unrankscore` | `unrankscore` | Unranked 谱面成绩记录 |
| `db_bp` | `bp` | 玩家 Best Performance（BP）记录 |
| `db_group` | `group` | QQ 群成员列表记录 |
| `db_medal` | `medal` | 奖牌元数据与中文翻译（从 Osekai 同步） |
| `db_solution` | `solution` | 奖牌解法数据 |
| `db_mostplayed` | `mostplayed` | 玩家 Most Played 谱面记录 |
| `db_yesterday` | `yesterday` | 昨日玩家数据快照（用于 Profile 对比与 `daily`） |
| `db_beatmaptype` | `beatmaptype` | 谱面类型模型推理缓存 |
| `db_user_daily` | `user_daily` | 玩家每日统计快照 |
| `db_yearly_stats` | `yearly_stats` | 预计算的个人年度统计缓存 |
| `db_banned_user` | `banned_user` | API 返回 404 的封禁/受限玩家隔离表（由 `add_banned_user` 从 `bind` 迁出） |

### 推荐索引

可通过 [scripts/build_yearly_indexes.py](file:///home/xiaobing/文档/GitHub/ATRIbot/scripts/build_yearly_indexes.py) 构建年度总结所需索引：
- `score`: `(user_id, ended_at)`（`idx_user_ended_at`）
- `bind`: `(id)`（`idx_bind_id`）
- `group`: `(id)`（`idx_group_id`）

---

## 定时任务（`APScheduler`）

在 [main.py](file:///home/xiaobing/文档/GitHub/ATRIbot/main.py) 的 `app_lifespan` 中注册：

| 触发周期 | 任务函数 | 说明 |
| --- | --- | --- |
| 每 `3600` 秒 | `job_fetch_token` | 异步刷新 osu! API v2 访问令牌 |
| 每日 `03:50` | `job_sync_cn1000_scheduled` | 滚页校准 CN#1000 榜单与水位线（与子模块 `02:00`/`03:00` 错开） |
| 每日 `04:00` | `job_shift_database` | 数据库每日数据转移/归档（纯 DB） |
| 每日 `04:02` | `job_update_bind_all` | 依次更新所有已绑定用户的 BP、基础资料与剩余 CN#1000 BP |
| 每日 `04:10` | `job_update_medals` | 同步最新 Osekai 奖牌数据与中文翻译（不走 osu! API） |
| 每 `5` 分钟 | `job_reclaim_expired_render_tasks` | 看门狗回收超时渲染租约 |
| 每 `1` 小时 | `ATRIproxy.cleanup_brk_cache` | 清理 `brkup` 冷却缓存 |
| 每年 12月24日–次年1月1日 每日 `08:30` | `job_precompute_yearly_stats_scheduled` | 仅在 12月24日–次年1月1日预计算年度统计（1月1日完成最终汇总后不再执行） |

> 与 `ATRIbot_submodule_score` 定时错开：子模块在 `02:00, 08:00, 14:00, 20:00`（6h 间隔）抓取成绩、在 `03:00` 记录 `user_daily`，在 `05:00` 推送远程成绩，在 `07:00, 15:00, 23:00` 同步 `bind` 表，两个应用各自强制全局 `<= 60 req/min` osu! API 限速且 API 窗口互不重叠。

---

## 渲染管线与运行时目录

### 渲染方式
- **HTML/CSS 渲染**（`html_renderer.py`）：使用 Jinja2 填充 `assets/templates/*.html` 模板，通过 **WeasyPrint** 排版为 PDF 并用 **pypdfium2** 光栅化为图片，用于 `help`、`pr`、`brk`、`medal`、`user_medals`、`yearly`、`yearly_group` 等页面。
- **图表绘制**：使用 **Matplotlib** + **Seaborn** 绘制分布密度图与统计图表（如 `gpp`、`avgstar`、`tdba`、`activity`）。
- **图像处理**：使用 **Pillow** 处理图像合成。

### 运行时目录
服务启动时会自动检查并创建以下目录（Docker 部署时 `./data` 与 `./logs` 挂载至宿主机）：
- `logs/`：滚动日志文件（按天午夜切分，见 [log_config.ini](file:///home/xiaobing/文档/GitHub/ATRIbot/log_config.ini)）
- `data/beatmaps/`、`data/beatmaps_tmp/`：`.osu` 谱面文件缓存
- `data/replay/`、`data/cover/`、`data/avatar/`：Replay、曲绘与头像缓存
- `data/news/`、`data/changelog/`：新闻与更新日志原文/译文缓存
- `data/tmp/{brk,pr,medal,medal_pr,profile,news,changelog,yearly}/`：各类渲染临时输出目录
