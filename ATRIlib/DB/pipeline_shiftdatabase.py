from datetime import datetime, timedelta, timezone
from pymongo import UpdateOne

from ATRIlib.DB.Mongodb import db_bind, db_user_daily, db_yesterday

BEIJING_TZ = timezone(timedelta(hours=8))

def pipeline_shiftdatabase():
    pipeline = [
        # 从user获取数据
        {
            "$lookup": {
                "from": "user",
                "localField": "user_id",
                "foreignField": "id",
                "as": "user_data"
            }
        },
        {
            "$unwind": {
                "path": "$user_data",
                "preserveNullAndEmptyArrays": True
            }
        },
        # 从bp获取数据
        {
            "$lookup": {
                "from": "bp",  # 假设db_bp中的集合名
                "localField": "user_id",
                "foreignField": "id",
                "as": "bp_data"
            }
        },
        {
            "$unwind": {
                "path": "$bp_data",
                "preserveNullAndEmptyArrays": True
            }
        },
    ]

    result = list(db_bind.aggregate(pipeline))

    db_yesterday.drop()

    for item in result:
        db_yesterday.insert(item)

    # 每天 04:00 转移昨日数据时，同步将绑定用户的昨日 statistics 带日期写入 user_daily
    now = datetime.now(BEIJING_TZ)
    yesterday_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    daily_ops = []
    seen_user_ids = set()
    for item in result:
        user_data = item.get("user_data")
        if not isinstance(user_data, dict):
            continue
        user_id = user_data.get("id")
        if not user_id or user_id in seen_user_ids:
            continue
        seen_user_ids.add(user_id)
        doc = {
            "user_id": user_id,
            "username": user_data.get("username"),
            "date": yesterday_str,
            "updated_at": now.isoformat(),
            "statistics": user_data.get("statistics") or {},
        }
        daily_ops.append(
            UpdateOne(
                {"user_id": user_id, "date": yesterday_str},
                {"$set": doc},
                upsert=True,
            )
        )

    if daily_ops:
        db_user_daily.bulk_write(daily_ops)

    return 'success'