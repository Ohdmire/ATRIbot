"""手动触发年度总结所需索引的构建。

用法:
    MONGO_URI='mongodb://user:pass@host:27017/osu' .venv/bin/python scripts/build_yearly_indexes.py

索引是持久化在 MongoDB 数据目录里的，建好之后重启服务/数据库都不会丢，
create_index 本身也是幂等的，重复执行没有副作用。
"""

import argparse
import logging
import os
import sys
import time

from pymongo import MongoClient
from pymongo.errors import OperationFailure

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
)

INDEX_SPECS = (
    ("score", [("user_id", 1), ("ended_at", 1)], "idx_user_ended_at"),
    ("bind", [("id", 1)], "idx_bind_id"),
    ("group", [("id", 1)], "idx_group_id"),
)


def _create_index(db, collection, keys, name, retries, retry_interval):
    for attempt in range(1, retries + 1):
        try:
            started = time.monotonic()
            logging.info(
                "%s: 开始构建 %s %s (第 %s 次尝试)", collection, name, keys, attempt
            )
            db[collection].create_index(keys, name=name)
            logging.info(
                "%s: 索引 %s 就绪，耗时 %.1fs",
                collection,
                name,
                time.monotonic() - started,
            )
            return True
        except OperationFailure as e:
            # 85/86: 同名索引或等价索引已存在，视为成功
            if e.code in (85, 86):
                logging.info("%s: 索引 %s 已存在", collection, name)
                return True
            logging.warning(
                "%s: 构建 %s 失败(%s)，%ss 后重试",
                collection,
                name,
                e,
                retry_interval,
            )
        except Exception as e:  # 连接中断等，mongod 重启后索引构建会整体回滚
            logging.warning(
                "%s: 构建 %s 异常(%r)，%ss 后重试",
                collection,
                name,
                e,
                retry_interval,
            )
        if attempt < retries:
            time.sleep(retry_interval)
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--uri", default=os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/osu")
    )
    parser.add_argument("--retries", type=int, default=20)
    parser.add_argument("--retry-interval", type=int, default=15)
    args = parser.parse_args()

    client = MongoClient(
        args.uri,
        serverSelectionTimeoutMS=15000,
        connectTimeoutMS=15000,
        socketTimeoutMS=0,
    )
    db = client.get_database()
    logging.info("目标库: %s", args.uri)

    failed = []
    for collection, keys, name in INDEX_SPECS:
        if not _create_index(
            db, collection, keys, name, args.retries, args.retry_interval
        ):
            failed.append(f"{collection}.{name}")

    for collection, _, _ in INDEX_SPECS:
        logging.info(
            "%s 当前索引: %s",
            collection,
            [(i["name"], dict(i["key"])) for i in db[collection].list_indexes()],
        )

    try:
        for stat in db["score"].aggregate([{"$indexStats": {}}]):
            logging.info("score 索引 %s 命中次数 %s", stat["name"], stat["accesses"])
    except Exception as e:
        logging.warning("读取 indexStats 失败: %r", e)

    if failed:
        logging.error("以下索引构建失败: %s", ", ".join(failed))
        return 1
    logging.info("全部索引已就绪")
    return 0


if __name__ == "__main__":
    sys.exit(main())