"""自动报价定时补漏：sweep_missed_quotes。

独立模块，只调 analyze_group（从 quote_analyzer import）。
两层门槛：第一层决定"扫不扫"，第二层在 analyze_group 内部决定"提不提"。
"""
import logging
from datetime import datetime, timedelta

log = logging.getLogger(__name__)


def sweep_missed_quotes(app):
    """定时补漏（每 5 分钟）。两层门槛：

    第一层：扫描门槛 —— 只补当前时间往前 60 分钟内的漏报
      扫 quote_group_state：
        a. owner 设备在线
        b. last_analyzed_msg_id < 群最新 message.id（有漏）
        c. 群最新 IN 消息时间 >= 当前时间 - 60min（最近的漏才补，离线 3 小时的不补）
      三个都满足 → 触发 analyze_group

    第二层：focus 窗口（在 analyze_group 内部，统一处理）
      锚点 = 这批新消息里最新那条客户消息的时间
      往前 60min 窗口内的才提配件
      不管 source 是 hook 还是 sweep，都一样

    两层独立：第一层决定"扫不扫"，第二层决定"提不提"。
    """
    from flask import has_app_context
    from sqlalchemy import text
    from backend.extensions import db
    from backend.models.quote_group_state import QuoteGroupState
    from backend.services.devices import pollable_devices
    from backend.services.quote_analyzer import analyze_group

    SWEEP_SCAN_WINDOW_MINUTES = 60

    pushed_ctx = None
    if not has_app_context():
        pushed_ctx = app.app_context()
        pushed_ctx.push()
    try:
        states_data = [
            (s.group_wxid, s.owner_device, s.last_analyzed_msg_id)
            for s in QuoteGroupState.query.all()
        ]
        if not states_data:
            return
        online_set = set(pollable_devices())
        now = datetime.utcnow()
        scan_cutoff = now - timedelta(minutes=SWEEP_SCAN_WINDOW_MINUTES)

        for group_wxid, owner_device, last_progress in states_data:
            try:
                if owner_device not in online_set:
                    continue
                latest_row = db.session.execute(text(
                    "SELECT MAX(m.id), MAX(CASE WHEN m.direction = 1 THEN m.create_time END) "
                    "FROM message m JOIN conversation c ON m.conversation_id = c.id "
                    "WHERE c.wxid = :g AND m.deleted_at IS NULL"
                ), {"g": group_wxid}).fetchone()
                latest_id = latest_row[0] if latest_row else None
                latest_in_time = latest_row[1] if latest_row else None
                if isinstance(latest_in_time, str):
                    try:
                        latest_in_time = datetime.fromisoformat(
                            latest_in_time.replace("Z", "+00:00").split("+")[0].split(".")[0]
                        )
                    except Exception:
                        latest_in_time = None

                if latest_id is None or latest_id <= last_progress:
                    continue
                if latest_in_time is None or latest_in_time < scan_cutoff:
                    continue

                log.info(
                    "补漏触发 group=%s owner=%s progress=%d→%d 最新消息=%s（距现在%dmin）",
                    group_wxid[:25], owner_device[:12],
                    last_progress, latest_id,
                    latest_in_time.strftime("%H:%M:%S"),
                    int((now - latest_in_time).total_seconds() / 60),
                )
                try:
                    analyze_group(group_wxid, source="sweep")
                except Exception:
                    log.exception("补漏失败 group=%s", group_wxid[:25])
                    db.session.rollback()
                db.session.remove()
            except Exception:
                log.exception("sweep 扫群 %s 异常", group_wxid[:25])
                db.session.rollback()
    finally:
        if pushed_ctx is not None:
            pushed_ctx.pop()
