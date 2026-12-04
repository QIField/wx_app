"""自动报价统一调度入口。

分层：
  quote_utils.py     共享工具（focus 窗口、空壳检测、剥 VIN/OE）
  quote_analyzer.py  分析核心（analyze_conversation 单聊 / analyze_group 群级）
  quote_sweep.py     定时补漏（sweep_missed_quotes，每 5min 扫落后的群）
  auto_quote.py      入口层（资格判定、去抖、进程内状态）+ re-export 对外 API

触发器挂在消息同步链路里，任何异常只记日志，绝不影响收信。
定时器线程无 Flask 上下文，fire 时经 init_app 存入的 app 包 app_context。

对外 API：analyze_conversation / analyze_group / sweep_missed_quotes 都 re-export 回来，
app.py 和测试代码 import 路径不变。
"""
import logging
import threading

from backend import qq_client  # noqa: F401  测试脚本 mock 这个模块属性
from backend.models.contact_remark_config import ContactRemarkConfig
from backend.models.conversation import Conversation
from backend.services.quote_utils import (
    NEW_MSG_FOCUS_WINDOW_MINUTES,
    _all_scenes_shell, _filter_focus_by_time, _has_part_text_in_window,
    _strip_noise_line,
)
from backend.services.rule_extract import should_trigger

log = logging.getLogger(__name__)

ANALYZE_DELAY = 3.0  # 静默去抖：客户连发图+文字的间隔内不再触发
SWEEP_INTERVAL_MINUTES = 5         # 补漏扫描周期（分钟）

# 测试 monkeypatch 的工厂变量（指向 threading.Timer）
_timer_factory = threading.Timer

_app = None
_timers = {}
_lock = threading.Lock()


# ---------- 初始化 ----------

def init_app(app):
    global _app
    _app = app


def _remark_enabled(conversation_id):
    """该会话是否开启了自动报价（群聊看群级配置，单聊看联系人级配置）。"""
    conv = Conversation.query.filter_by(id=conversation_id).first()
    if conv is None:
        return False
    scope = "group" if conv.chat_type == Conversation.CHAT_GROUP else "user"
    q = ContactRemarkConfig.query.filter_by(
        scope_type=scope, target_wxid=conv.wxid, deleted_at=None,
    )
    row = q.filter(ContactRemarkConfig.openid == conv.openid).first()
    if row is None:
        # 兼容迁移过渡：早期数据 openid 为 NULL
        row = q.filter(ContactRemarkConfig.openid.is_(None)).first()
    return bool(row.auto_quote_enabled) if row else False


def is_eligible(conversation_id, message_time=None) -> bool:
    """资格判定：通讯录开关 AND 设备级 AI 开关 AND 时间闸门。

    message_time（datetime，可选）：若有值且 ai_enabled_at 闸门已生效
    （AI 最近从关→开），则 message_time < ai_enabled_at 的历史消息直接跳过。
    这层闸门挡掉补拉历史消息、AI 开关开启前已入库的旧消息。
    """
    if not _remark_enabled(conversation_id):
        return False
    conv = Conversation.query.filter_by(id=conversation_id).first()
    if conv is None:
        return False
    cfg = merged_config(conv.openid)
    if not cfg["ai_enabled"]:
        return False
    gate_at = cfg.get("ai_enabled_at_dt")
    if gate_at and message_time and message_time < gate_at:
        return False
    return True


# ---------- 去抖计时 ----------

def reset_timer(key, openid=None):
    """起/重置 3s 静默计时。key 可以是 conv_id(int) 或 group_wxid(str)。

    openid: 哪个设备触发的（群聊时用于传给 analyze_group，让它感知 Leader 切换）。
    """
    with _lock:
        old = _timers.pop(key, None)
        if old:
            old.cancel()
        timer = _timer_factory(ANALYZE_DELAY, _analyze_with_context,
                               args=(key, openid))
        timer.daemon = True
        _timers[key] = timer
        timer.start()


def cancel_timer(key):
    with _lock:
        timer = _timers.pop(key, None)
    if timer:
        timer.cancel()


# ---------- 群级状态管理 ----------

def _upsert_group_state(group_wxid, openid):
    """首次收到该群消息时建 quote_group_state 记录；后续只更新 owner_device。"""
    from datetime import datetime as _dt
    from backend.extensions import db
    from backend.models.quote_group_state import QuoteGroupState

    row = QuoteGroupState.query.get(group_wxid)
    if row is None:
        row = QuoteGroupState(group_wxid=group_wxid, owner_device=openid)
        db.session.add(row)
        db.session.commit()
    elif row.owner_device != openid:
        row.owner_device = openid
        row.updated_at = _dt.utcnow()
        db.session.commit()


# ---------- 入口触发器 ----------

def on_new_message(conversation_id, message_time=None):
    """钩子入口：每条消息入库后调。只做资格判定 + 起定时器 + 群级状态维护。

    群聊：算出 conv.wxid → upsert quote_group_state → reset_timer key 改成群 wxid
    单聊：保持原样 → 按 conv_id 去抖（天然只有一台设备处理）
    """
    try:
        conv = Conversation.query.filter_by(id=conversation_id, deleted_at=None).first()
        if conv is None:
            return
        if not is_eligible(conversation_id, message_time=message_time):
            return
        if conv.chat_type == Conversation.CHAT_SINGLE:
            reset_timer(conversation_id)
            return
        # 群聊：upsert 状态 + 按群 wxid 去抖 + 传 openid 让 analyze_group 感知 Leader
        _upsert_group_state(conv.wxid, conv.openid)
        reset_timer(conv.wxid, openid=conv.openid)
    except Exception:  # noqa: BLE001
        log.exception("自动报价资格判定失败 conv=%s", conversation_id)


# ---------- 分析编排（包一层 app_context） ----------

def _analyze_with_context(key, openid=None):
    """定时器线程入口：无 Flask 上下文，包一层。失败只记日志。

    key=str 且以 @chatroom 结尾 → 群级 analyze_group + caller_openid
    其他（int conv_id 或 str 单聊 wxid）→ 保持 analyze_conversation
    """
    with _app.app_context():
        try:
            if isinstance(key, str) and key.endswith("@chatroom"):
                analyze_group(key, caller_openid=openid)
            else:
                analyze_conversation(key)
        except Exception:  # noqa: BLE001
            log.exception("自动报价分析失败 key=%s", key)
        finally:
            from backend.extensions import db
            db.session.remove()


# ---------- Re-export（对外 API 保持不变 + 测试用属性） ----------

from backend.api.quote_config import merged_config  # noqa: E402  测试用
from backend.services.quote_analyzer import analyze_conversation, analyze_group  # noqa: E402
from backend.services.quote_sweep import sweep_missed_quotes  # noqa: E402
