from datetime import datetime, timedelta, timezone
from pymongo import MongoClient, UpdateOne
from ATRIlib.Config.config import mongodb_uri

BEIJING_TZ = timezone(timedelta(hours=8))
_clients: dict[str, MongoClient] = {}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_api_utc(dt: datetime) -> str:
    """严格遵循 osu! API UTC ISO-8601 格式：YYYY-MM-DDTHH:MM:SSZ。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now_iso() -> str:
    return format_api_utc(utc_now())


def parse_api_utc(value) -> datetime | None:
    """解析数据库/API 中的 ISO 时间字符串或 datetime 为 UTC datetime（naive 视为 UTC）。"""
    if not value:
        return None
    try:
        if isinstance(value, datetime):
            dt = value
        else:
            dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def beijing_today_str() -> str:
    """仅用于内存业务逻辑判断当前 UTC+8 日期，不写入数据库时间戳字段。"""
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def beijing_day_start_utc(date_str: str | None = None) -> datetime:
    """将 UTC+8 自然日 (YYYY-MM-DD) 转换为对应日初的 UTC datetime。"""
    target = date_str or beijing_today_str()
    bj_start = datetime.strptime(target, "%Y-%m-%d").replace(tzinfo=BEIJING_TZ)
    return bj_start.astimezone(timezone.utc)


def latest_beijing_schedule_utc(hour: int = 4, minute: int = 2) -> datetime:
    """返回最近一次（<= 当前时间）的北京每日定时点对应的 UTC datetime（整秒）。"""
    now_bj = utc_now().astimezone(BEIJING_TZ)
    target_bj = now_bj.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now_bj < target_bj:
        target_bj -= timedelta(days=1)
    return target_bj.astimezone(timezone.utc)


class Mongodb:
    def __init__(self, collection_name):
        if mongodb_uri not in _clients:
            _clients[mongodb_uri] = MongoClient(mongodb_uri)
        self.client = _clients[mongodb_uri]
        self.db = self.client.get_database()
        self.collection = self.db[collection_name]

    def insert(self, data):
        self.collection.insert_one(data)

    def insert_many(self, data):
        self.collection.insert_many(data)

    def find(self, query):
        return self.collection.find(query)

    def find_one(self, query):
        return self.collection.find_one(query)

    def update(self, query, data, upsert=True):
        self.collection.update_one(query, data, upsert)

    def delete(self, query):
        self.collection.delete_one(query)

    def count(self):
        return self.collection.count_documents({})

    def close(self):
        self.client.close()
        
    def aggregate(self, pipeline):
        return self.collection.aggregate(pipeline)

    def drop(self):
        self.collection.drop()

    def bulk_write(self, operations):
        return self.collection.bulk_write(operations)


# 使用新的初始化方式
db_user = Mongodb('user')
db_bind = Mongodb('bind')
db_score = Mongodb('score')
db_bp = Mongodb('bp')
db_group = Mongodb('group')
db_medal = Mongodb('medal')
db_solution = Mongodb('solution')
db_mostplayed = Mongodb('mostplayed')
db_yesterday = Mongodb('yesterday')
db_beatmaptype = Mongodb('beatmaptype')
db_unrankscore = Mongodb('unrankscore')
db_user_daily = Mongodb('user_daily')
db_yearly_stats = Mongodb('yearly_stats')
db_banned_user = Mongodb('banned_user')
db_cn1000 = Mongodb('cn1000')
db_render_pending = Mongodb('render_pending')
db_render_rendering = Mongodb('render_rendering')
db_render_done = Mongodb('render_done')
db_render_skip = Mongodb('render_skip')
db_render_watermark = Mongodb('render_watermark')
db_oauth_state = Mongodb('oauth_state')
db_render_daily_issues = Mongodb('render_daily_issues')


def ensure_render_and_cn1000_indexes():
    """为 cn1000、渲染队列及增量更新字段建立索引。"""
    db_cn1000.collection.create_index("user_id", unique=True)
    db_cn1000.collection.create_index([("active", 1), ("country_rank", 1)])
    db_bp.collection.create_index([("id", 1), ("updated_at", 1)])
    db_user.collection.create_index([("id", 1), ("updated_at", 1)])
    db_bind.collection.create_index([("user_id", 1), ("verify", 1)])
    db_render_pending.collection.create_index(
        [("priority", -1), ("pp", -1), ("created_at", 1)]
    )
    db_render_rendering.collection.create_index("lease_until")
    db_render_done.collection.create_index("updated_at")
    db_render_skip.collection.create_index("updated_at")
    db_oauth_state.collection.create_index("expires_at")
    db_render_daily_issues.collection.create_index([("resolved", 1), ("date", -1)])


def add_banned_user(user_id, username=None, reason="api_404", source="bind_job"):
    """把被封禁的玩家从 bind 搬到 banned_user（其它数据一律不动）。"""
    qq_ids = [
        item["id"]
        for item in db_bind.collection.find({"user_id": user_id}, {"id": 1})
    ]
    update = {
        "$set": {
            "user_id": user_id,
            "username": username,
            "reason": reason,
            "source": source,
            "banned_at": datetime.now(BEIJING_TZ).isoformat(),
        }
    }
    if qq_ids:
        update["$addToSet"] = {"qq_ids": {"$each": qq_ids}}
    db_banned_user.update({"_id": user_id}, update)
    if qq_ids:
        db_bind.collection.delete_many({"user_id": user_id})
    return qq_ids

# 写入unrankscore
def update_db_unrankscore(scoredata):
    db_unrankscore.update(
        {"id": scoredata["id"]},  # 查询条件
        {"$set": scoredata},  # 插入的数据
        upsert=True  # 如果不存在则插入
    )

# 写入用户信息
def update_db_user(userdata):
    now_iso = utc_now_iso()
    doc = {
        **userdata,
        "updated_at": now_iso,
    }
    db_user.update(
        {"id": userdata["id"]},  # 查询条件
        {"$set": doc},  # 插入的数据
        upsert=True  # 如果不存在则插入
    )


# 按日期记录绑定用户统计数据（重点记录 statistics 字段）
def update_db_user_daily(userdata, date_str=None):
    now = datetime.now(BEIJING_TZ)
    if date_str is None:
        date_str = now.strftime("%Y-%m-%d")

    doc = {
        "user_id": userdata["id"],
        "username": userdata.get("username"),
        "date": date_str,
        "updated_at": now.isoformat(),
        "statistics": userdata.get("statistics") or {},
    }
    db_user_daily.update(
        {"user_id": userdata["id"], "date": date_str},
        {"$set": doc},
        upsert=True,
    )

# 写入到bp表
def update_db_bp(user_id, bpdata):
    now_iso = utc_now_iso()
    doc = {
        **bpdata,
        "id": user_id,
        "updated_at": now_iso,
    }
    db_bp.update(
        {"id": user_id},  # 查询条件
        {"$set": doc},  # 插入的数据
        upsert=True  # 如果不存在则插入
    )


# 写入绑定信息
def update_db_bind(qq_id, userdata, verify=None, verified_osu_id=None):
    now_iso = utc_now_iso()
    existing = db_bind.find_one({"id": qq_id})
    update_doc = {
        "id": qq_id,
        "user_id": userdata["id"],
        "updated_at": now_iso,
    }
    if verify is not None:
        update_doc["verify"] = bool(verify)
        update_doc["verified_osu_id"] = verified_osu_id
    elif existing is None or existing.get("user_id") != userdata["id"]:
        update_doc["verify"] = False
        update_doc["verified_osu_id"] = None

    db_bind.update(
        {"id": qq_id},  # 查询条件
        {"$set": update_doc},  # 插入的数据
        upsert=True  # 如果不存在则插入
    )


# 写入用户分数
def update_db_score(scoredata):
    db_score.update(
        {"id": scoredata["id"]},  # 查询条件
        {"$set": scoredata},  # 插入的数据
        upsert=True  # 如果不存在则插入
    )

# 写入群员列表
def update_db_group(group_id,members_list):
    db_group.update(
        {"id": group_id},  # 查询条件
        {"$set": {"id": group_id, "qq_id_list": members_list}},  # 插入的数据
        upsert=True  # 如果不存在则插入
    )

# 写入游玩记录
def update_db_mostplayed(user_id,mostplayed_list):
    db_mostplayed.update(
        {"id": user_id},  # 查询条件
        {"$set": {"id": user_id, "mostplayed_list": mostplayed_list}},  # 插入的数据
        upsert=True  # 如果不存在则插入
    )

# a=MongoDB('localhost',27017,'osu','username')


# documents = [
#     {"name": "John", "age": 30, "city": "New York"},
#     {"name": "Jane", "age": 25, "city": "Chicago"},
#     {"name": "Mike", "age": 18, "city": "Los Angeles"},
#     {"name": "Anna", "age": 22, "city": "San Francisco"},
#     {"name": "Tom", "age": 32, "city": "Boston"},
# ]

# for doc in documents:
#     a.update(
#         {"name": doc["name"]},  # 查询条件
#         {"$setOnInsert": doc},  # 插入的数据
#         upsert=True  # 如果不存在则插入
#     )

# b=a.find({'name':'ATRI1024'})
# for i in b:
#     print(i)
# print(b)

def bulk_update_db_score(processed_bps):
    bulk_operations = [
        UpdateOne(
            {'id': bp['id'], 'beatmap_id': bp['beatmap_id']},
            {'$set': bp},
            upsert=True
        ) for bp in processed_bps
    ]
    db_score.bulk_write(bulk_operations)