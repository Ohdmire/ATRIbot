from datetime import datetime, timedelta, timezone
from pymongo import MongoClient, UpdateOne
from ATRIlib.Config.config import mongodb_uri

BEIJING_TZ = timezone(timedelta(hours=8))


class Mongodb:
    def __init__(self, collection_name):
        self.client = MongoClient(mongodb_uri)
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
    db_user.update(
        {"id": userdata["id"]},  # 查询条件
        {"$set": userdata},  # 插入的数据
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
def update_db_bp(user_id,bpdata):
    db_bp.update(
        {"id": user_id},  # 查询条件
        {"$set": bpdata},  # 插入的数据
        upsert=True  # 如果不存在则不插入
    )

# 写入绑定信息
def update_db_bind(qq_id, userdata):
    db_bind.update(
        {"id": qq_id},  # 查询条件
        {"$set": {"id": qq_id, "user_id": userdata['id']}},  # 插入的数据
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