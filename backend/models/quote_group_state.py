"""quote_group_state 群级报价状态表（统一调度中心核心表）。

每个群 wxid 一行，记录该群自动报价的统一进度条和当前负责设备。
多设备共享一张表，互斥锁（mutex_lock）和状态表是互补关系：
- mutex_lock 管"谁能跑"（分布式锁）
- quote_group_state 管"跑到哪了"（全局进度条）
"""
from backend.extensions import db


class QuoteGroupState(db.Model):
    """群级报价状态：每群唯一，跨设备共享。"""

    __tablename__ = "quote_group_state"

    group_wxid = db.Column(db.String(128), primary_key=True, comment="群 wxid（主键）")
    owner_device = db.Column(db.String(64), nullable=False, comment="当前负责报价的设备 openid（Leader）")
    last_analyzed_msg_id = db.Column(
        db.BigInteger, nullable=False, default=0,
        comment="全局进度条：该群已分析到的 message.id（跨 conv 可比）",
    )
    last_analyzed_at = db.Column(db.DateTime, comment="最后一次分析完成时间")
    last_message_at = db.Column(db.DateTime, comment="该群最新 IN 消息时间（补漏判断用）")
    updated_at = db.Column(
        db.DateTime, nullable=False,
        server_default=db.func.now(), onupdate=db.func.now(),
    )

    __table_args__ = (
        db.Index("idx_qgs_owner", "owner_device"),
        db.Index("idx_qgs_last_msg", "last_message_at"),
    )
