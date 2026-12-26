# HTTP API 接口文档

ATRIbot 后端基于 FastAPI 构建，默认监听 `0.0.0.0:8008`。所有业务路由均同时支持 `GET` 与 `POST` 方法，并在 [main.py](file:///home/xiaobing/文档/GitHub/ATRIbot/main.py) 中定义。

## 公共请求体模型

大部分接口接收 JSON 请求体，对应 `IName` 或 `ItemN` 模型：

### `IName`

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `qq_id` | `int` | 必填 | 请求者 QQ 号 |
| `vs_qq_id` | `int \| null` | `null` | 对比对象的 QQ 号 |
| `osuname` | `str \| null` | `null` | osu! 用户名 |
| `vsname` | `str \| null` | `null` | 对比对象的 osu! 用户名 |
| `pp_range` | `int \| null` | `null` | PP 匹配范围 |
| `star_min` | `float \| null` | `5.00` | 最小星数 |
| `star_max` | `float \| null` | `5.00` | 最大星数 |
| `pt_range` | `int \| null` | `null` | Play Time 范围 |
| `tth_range` | `int \| null` | `null` | Total Hits 范围 |
| `pp_lists` | `list \| null` | `[]` | `addpp` 传入的 PP 列表 |
| `users_id_list` | `list \| null` | `[]` | 用户 ID 列表 |
| `beatmap_id` | `int \| null` | `null` | 谱面 ID（bid） |
| `group_id` | `int \| null` | `null` | QQ 群号 |
| `mods_list` | `list \| null` | `[]` | Mod 过滤列表 |
| `group_member_list` | `list \| null` | `[]` | 群成员 QQ 号列表 |
| `is_yesterday` | `bool \| null` | `false` | 是否查询昨日数据（用于 Profile） |
| `is_old` | `bool \| null` | `false` | 是否使用 Stable/旧版记分规则排序 |
| `index` | `int \| null` | `1` | 索引/页码（`grouppp` 未传时默认 `0`） |
| `cache` | `bool \| null` | `true` | 是否使用缓存 |

### `ItemN`

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `pp` | `int \| null` | `null` | PP 数值 |
| `rank` | `int \| null` | `null` | 全球排名 |
| `beatmap_id` | `int \| null` | `null` | 谱面 ID |
| `group_id` | `int \| null` | `null` | QQ 群号 |
| `group_member_list` | `list \| null` | `[]` | 群成员 QQ 号列表 |
| `medalid` | `int \| null` | `null` | 奖牌 ID |
| `medal_name` | `str \| null` | `null` | 奖牌名称关键词 |
| `stream_name` | `str \| null` | `"lazer"` | 更新日志分支（如 `lazer`、`stable`） |
| `news_index` | `int \| null` | `0` | 新闻索引 |
| `index` | `int \| null` | `1` | 分页/条目索引 |
| `cache` | `bool \| null` | `true` | 是否使用缓存 |
| `is_raw_news` | `bool \| null` | `false` | 是否返回未翻译原文新闻 |

> **错误处理**：`ValueError` 返回 HTTP `400`（`{"error": "Bad Request", "message": "..."}`）；未捕获异常返回 HTTP `500`（`{"error": "Internal Server Error", "message": "发生了预期外的错误"}`）。

---

## 路由列表

### 1. 玩家绑定、资料与成绩

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/qq/bind` | `IName` | `str` | 绑定 QQ 与 osu! 账号 |
| `/qq/update` | `IName` | `str` | 更新玩家头像缓存 |
| `/qq/profile` | `IName` | `image/jpeg` / `str` | 渲染玩家 Profile 图（支持 `vs_qq_id` 与 `is_yesterday`） |
| `/qq/profile/monitor` | `ItemN` | `str` | 监视群内玩家 Profile 变化 |
| `/qq/pr` | `IName` | `image/jpeg` / `str` | 查询最近游玩并 Pass 的成绩图 |
| `/qq/re` | `IName` | `image/jpeg` / `str` | 查询最近游玩成绩图（含未 Pass） |
| `/qq/rctpp` | `IName` | `image/jpeg` / `str` | 查询最近游玩成绩图（支持 `index`） |
| `/qq/rctpp2` | `IName` | `str` | 查询最近游玩成绩（文本版） |
| `/qq/mostplayed` | `IName` | `str` | 查询 Most Played 谱面统计 |
| `/qq/tdba` | `IName` | `image/jpeg` / `str` | 渲染 24 小时 BP 分布图 |
| `/qq/tdbasim` | `IName` | `str` | 计算 24 小时 BP 分布相似度 |
| `/qq/test1` | `IName` | `str` | Interbot 测试接口 1 |
| `/qq/test2` | `IName` | `str` | Interbot 测试接口 2 |

### 2. 谱面排行与谱面分类

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/qq/brk` | `IName` | `image/jpeg` / `str` | 群内指定谱面排行榜（支持 `mods_list`、`is_old`） |
| `/qq/brk/pr` | `IName` | `image/jpeg` / `str` | 群内最近游玩谱面排行榜 |
| `/qq/brkup` | `IName` | `str` | 更新群内玩家在该谱面上的成绩（带请求频率限制缓存） |
| `/qq/bd` | `IName` | `image/jpeg` / `str` | 仅限 Stable 成绩的群内谱面榜单 |
| `/qq/beatmaptype/all` | `IName` | `str` | 分析玩家 BP1-100 的谱面类型分布（ONNX 模型） |

### 3. 奖牌（Medal）

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/qq/medal` | `ItemN` | `image/png` / `str` | 按 `medalid` 查询奖牌详情图 |
| `/qq/medal/search` | `ItemN` | `image/png` / `str` | 按 `medal_name` 搜索奖牌详情图 |
| `/qq/medal/pr` | `IName` | `image/png` / `str` | 渲染玩家最近解锁的奖牌图（支持 `index`） |
| `/qq/medal/pr/all` | `IName` | `image/png` / `str` | 渲染玩家全部已解锁奖牌总览图 |
| `/qq/medal/uu` | `IName` | `str` | 查询玩家部分未解锁/特殊奖牌（文本版） |
| `/qq/medal/pic` | `IName` | `image/png` / `str` | 查询玩家特殊奖牌（图片版） |
| `/qq/medal/update` | 无 | `str` | 从 Osekai 拉取并更新本地 MongoDB 奖牌数据与翻译 |

### 4. 年度总结（有并发信号量 `Semaphore(1)` 保护，仅在每年 12月24日–次年1月7日开放）

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/qq/yearly` | `IName` | `image/jpeg` / `str` | 生成个人年度 Pass 总结图 |
| `/qq/yearly/refresh` | `IName` | `image/jpeg` / `str` | 强制刷新并重新生成个人年度总结图 |
| `/qq/yearly/group` | `ItemN` | `image/jpeg` / `str` | 生成群年度 Pass 总结图（按 `group_id`） |

### 5. 群统计与对比

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/qq/grouppp` | `IName` | `str` | 群 PP 排行（文本分页，未传 `index` 默认 `0`） |
| `/qq/grouppp/draw` | `IName` | `image/png` / `str` | 群 PP 分布密度图 |
| `/qq/activity` | `ItemN` | `image/jpeg` / `str` | 群活跃度统计图 |
| `/qq/joindate` | `IName` | `str` | 群内玩家注册时间（群同期/群老登） |
| `/qq/finddiff` | `ItemN` | `str` | 查看今日倒刷 PP 的群友 |
| `/qq/finddiff/details` | `IName` | `str` | 查看指定玩家今日倒刷详情 |
| `/qq/replay` | `IName` | `str` | 对比两名玩家的 Replay 相似度 |
| `/qq/replaygroup` | `IName` | `str` | 对比玩家与群成员的 Replay 相似度 |

### 6. PP / Rank 推算与同分段统计

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/whatif_backrank` | `ItemN` | `str` | 根据 `pp` 估算全球排名 |
| `/whatif_backpp` | `ItemN` | `str` | 根据 `rank` 估算所需 PP |
| `/qq/addpp` | `IName` | `str` | 计算追加 `pp_lists` 后的总 PP 与排名变化 |
| `/qq/choke` | `IName` | `str` | 统计 BP 中 miss ≤ 1 的成绩并估算无 miss 总 PP |
| `/qq/pttpp` | `IName` | `str` | 根据 BP1 等信息推算总 PP |
| `/qq/bpsim` | `IName` | `str` | 查找数据库内同分段有相同 BP 谱面的玩家 |
| `/qq/avgstar` | `IName` | `image/jpeg` / `str` | 统计指定星数区间（`star_min` ~ `star_max`）的平均 PP |
| `/qq/avgpp` | `IName` | `str` | 统计相近 PP 玩家的平均 BP 数据 |
| `/qq/avgpt` | `IName` | `str` | 统计相近 Play Time 玩家的平均数据 |
| `/qq/avgtth` | `IName` | `str` | 统计相近 Total Hits 玩家的平均数据 |

### 7. 帮助、新闻、更新日志与 Lazer

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/help` | 无 | `image/jpeg` / `str` | 渲染帮助菜单图片（数据源：`assets/help/help.json`） |
| `/news` | `ItemN` | `image/jpeg` / `str` | 渲染 osu! 新闻图（支持 `news_index` 与 `is_raw_news`） |
| `/qq/changelog` | `ItemN` | `str` | 获取指定分支（`stream_name`）的更新日志状态 |
| `/qq/changelog/draw` | `ItemN` | `image/jpeg` / `str` | 渲染更新日志图片（带信号量 `Semaphore(1)`） |
| `/lazer/update` | 无 | `str` | 获取 osu!lazer 最新更新及镜像下载信息 |

### 8. 后台维护与任务触发接口

| 路由 | 请求体 | 返回类型 | 说明 |
| --- | --- | --- | --- |
| `/job/token` | 无 | `str` | 立即刷新 osu! API v2 Access Token |
| `/job/shift` | 无 | `str` | 转移/归档数据库记录 |
| `/job/updategroup` | `ItemN` | `str` | 手动更新群成员列表 |
| `/job/compress` | 无 | `str` | 压缩 `score` 集合历史数据 |
| `/job/update_info_all` | 无 | `str` | 更新全库用户基本信息 |
| `/job/update_bp_all` | 无 | `str` | 更新全库用户 BP 数据 |
| `/job/update_info_bind` | 无 | `str` | 更新已绑定用户基本信息 |
| `/job/update_bp_bind` | 无 | `str` | 更新已绑定用户 BP 数据 |
| `/job/update_bind_all` | 无 | `str` | 依次执行绑定用户 BP 更新与基本信息更新（间隔 60s） |
