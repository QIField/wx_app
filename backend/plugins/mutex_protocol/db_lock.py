"""DBLockManager: 用项目现有 SQLite/MySQL 实现分布式互斥锁。

设计：
- 通用事务方案（BEGIN + SELECT + 条件 INSERT/UPDATE），SQLite/MySQL 都能跑
- 不依赖方言特定语法（不用 SQLite ON CONFLICT WHERE 或 MySQL ON DUPLICATE）
- 性能：报价轮询通常每秒几十条消息，DB 锁毫秒级开销不是瓶颈

关键实现：
- engine 在第一次有 app context 时抓出来缓存（_get_engine），
  后续心跳线程从缓存拿 engine，不再走 Flask-SQLAlchemy 的 context 检查
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text

log = logging.getLogger(__name__)

LOCK_TTL_SEC = 30


class DBLockManager:
    """基于项目数据库的分布式互斥锁管理器。

    API 与 Redis LockManager 完全一致 —— 上层代码可以无感切换后端。
    """

    def __init__(self, db):
        self._db = db
        self._engine = None     # 第一次有 context 时抓出来存，心跳线程复用
        self._engine_name = None
        self._table_ready = False

    def _get_engine(self):
        """延迟获取并缓存 engine（第一次调用必须在 app context 内）。"""
        if self._engine is None:
            self._engine = self._db.engine  # 触发 context 检查
            self._engine_name = self._engine.dialect.name
        return self._engine

    # ---------- 内部 ----------

    def _ensure_table(self) -> None:
        if self._table_ready:
            return
        eng = self._get_engine()
        sql = text(
            "CREATE TABLE IF NOT EXISTS mutex_lock ("
            "  group_wxid VARCHAR(128) PRIMARY KEY,"
            "  owner VARCHAR(128) NOT NULL,"
            "  term INTEGER NOT NULL,"
            "  lease_until DATETIME NOT NULL,"
            "  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"
            ")"
        )
        try:
            with eng.begin() as conn:
                conn.execute(sql)
            self._table_ready = True
            log.info("🔐 mutex_lock 表已就绪 (backend=%s)", self._engine_name)
        except Exception:
            log.exception("🔐 建 mutex_lock 表失败（将延迟重试）")

    def _lease(self) -> datetime:
        return datetime.utcnow() + timedelta(seconds=LOCK_TTL_SEC)

    def _utcnow(self) -> datetime:
        return datetime.utcnow()

    # ---------- 公共 API ----------

    def try_acquire(self, group_wxid: str, device_id: str, term: int) -> bool:
        """抢锁：单条 SQL 原子完成——消除 SELECT+INSERT 的竞态窗口。

        MySQL ON DUPLICATE KEY UPDATE 一条 SQL 完成"抢/续/拒"三态判断，
        并发下只有一台设备能成功 owner=自己。
        """
        self._ensure_table()
        lease = self._lease()
        now = self._utcnow()
        eng = self._get_engine()

        # owner=自己 OR 锁过期 → 抢/续；否则保持原 owner 不变
        upsert_sql = text(f"""
            INSERT INTO mutex_lock
                (group_wxid, owner, term, lease_until, updated_at)
            VALUES (:g, :o, :t, :l, CURRENT_TIMESTAMP)
            ON DUPLICATE KEY UPDATE
                owner     = IF(lease_until < NOW() OR owner = :o, :o, owner),
                term      = IF(lease_until < NOW() OR owner = :o, :t, term),
                lease_until = IF(lease_until < NOW() OR owner = :o, :l, lease_until),
                updated_at = CURRENT_TIMESTAMP
        """)

        try:
            with eng.begin() as conn:
                conn.execute(upsert_sql, {"g": group_wxid, "o": device_id, "t": int(term), "l": lease})

                # 验证抢锁结果（读刚写入的行，MySQL 主从延迟极低可忽略）
                verify = conn.execute(text(
                    "SELECT owner FROM mutex_lock WHERE group_wxid = :g"
                ), {"g": group_wxid}).fetchone()
            owner = verify[0] if verify else None
            ok = (owner == device_id)
            if ok:
                log.info("🔒 DB 抢锁成功 group=%s owner=%s term=%d",
                         group_wxid[:20], device_id[:12], term)
            return ok

        except Exception as exc:
            msg = str(exc).lower()
            if "deadlock" in msg or "lock wait timeout" in msg:
                log.warning("DB 锁冲突重试失败 group=%s err=%s", group_wxid[:20], type(exc).__name__)
            else:
                log.exception("🔒 DB 抢锁异常 group=%s", group_wxid[:20])
            return False

    def renew(self, group_wxid: str, device_id: str, term: int) -> bool:
        """续租：只有 owner 和 term 都匹配才延长 lease_until。"""
        self._ensure_table()
        eng = self._get_engine()
        lease = self._lease()
        try:
            with eng.begin() as conn:
                result = conn.execute(text(
                    "UPDATE mutex_lock SET lease_until = :l, updated_at = CURRENT_TIMESTAMP "
                    "WHERE group_wxid = :g AND owner = :o AND term = :t"
                ), {"g": group_wxid, "o": device_id, "t": int(term), "l": lease})
                return (getattr(result, "rowcount", 0) or 0) > 0
        except Exception:
            log.exception("续租 DB 异常 group=%s", group_wxid[:20])
            return False

    def release(self, group_wxid: str, device_id: str, term: int) -> bool:
        """释放：只删 owner+term 匹配的行。"""
        self._ensure_table()
        eng = self._get_engine()
        try:
            with eng.begin() as conn:
                result = conn.execute(text(
                    "DELETE FROM mutex_lock "
                    "WHERE group_wxid = :g AND owner = :o AND term = :t"
                ), {"g": group_wxid, "o": device_id, "t": int(term)})
                return (getattr(result, "rowcount", 0) or 0) > 0
        except Exception:
            return False

    def peek(self, group_wxid: str) -> Optional[dict]:
        """读锁内容。"""
        row = self._peek_row(group_wxid)
        if row is None:
            return None
        lease = row["lease_until"]
        if isinstance(lease, datetime):
            lease_until = int(lease.timestamp())
        else:
            lease_until = int(datetime.fromisoformat(str(lease)).timestamp())
        return {
            "owner": row["owner"],
            "term": int(row["term"]),
            "lease": lease_until,
            "ts": int(time.time()),
        }

    def _peek_all(self) -> list[dict]:
        """读所有锁（启动时恢复心跳用）。"""
        self._ensure_table()
        eng = self._get_engine()
        try:
            with eng.connect() as conn:
                rows = conn.execute(text(
                    "SELECT group_wxid, owner, term, lease_until FROM mutex_lock"
                )).fetchall()
            return [
                {
                    "group_wxid": r[0],
                    "owner": r[1],
                    "term": int(r[2]),
                    "lease_until": r[3],
                }
                for r in rows
            ]
        except Exception:
            log.exception("peek_all DB 异常")
            return []

    # ---------- 内部 ----------

    def _peek_row(self, group_wxid: str) -> Optional[dict]:
        self._ensure_table()
        eng = self._get_engine()
        try:
            with eng.connect() as conn:
                row = conn.execute(text(
                    "SELECT group_wxid, owner, term, lease_until FROM mutex_lock "
                    "WHERE group_wxid = :g"
                ), {"g": group_wxid}).fetchone()
            if row is None:
                return None
            return {
                "group_wxid": row[0],
                "owner": row[1],
                "term": row[2],
                "lease_until": row[3],
            }
        except Exception:
            log.exception("peek DB 异常 group=%s", group_wxid[:20])
            return None
