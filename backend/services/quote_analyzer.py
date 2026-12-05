"""自动报价分析核心：两种入口（单 conv vs 跨 conv 群级）。

模块分工：
  quote_utils.py    共享工具（focus 窗口、空壳检测、剥 VIN/OE）
  quote_analyzer.py 分析核心（analyze_conversation / analyze_group）
  quote_sweep.py    定时补漏（sweep_missed_quotes）
  auto_quote.py     入口层（资格判定、去抖、进程内状态）+ re-export 对外 API
"""
import logging
from datetime import datetime

from backend import qq_client
from backend.api.quote_config import merged_config
from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.models.quote_inquiry import QuoteInquiry
from backend.services.quote_context import (
    build_chat_content, build_empty_check, fetch_recent_messages,
    fetch_recent_messages_by_group, split_by_progress,
)
from backend.services.quote_dispatch import dispatch, parse_scenarios
from backend.services.quote_utils import (
    _all_scenes_shell, _filter_focus_by_time, _has_part_text_in_window,
)
from backend.services.rule_extract import (
    rule_extract, should_trigger, _looks_like_quote_reply,
)

log = logging.getLogger(__name__)


def _progress_and_commit(conv_or_state, max_new_id):
    """统一推进进度条并 commit（单聊是 conv.last_analyzed_msg_id，群聊是 state.last_analyzed_msg_id）。"""
    from backend.extensions import db
    conv_or_state.last_analyzed_msg_id = max_new_id
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()


def _analyze_phase(self_wxids, new_msgs, messages, focus_ids, conv_or_state, log_tag, **commit_info):
    """共享分析主流程（should_trigger → rule_extract → AI 兜底 → dispatch → 发价）。"""
    from backend.models.message import Message

    if not should_trigger(new_msgs, self_wxids=self_wxids):
        _progress_and_commit(conv_or_state, max(m.id for m in new_msgs))
        return

    # Step 1：普通识别（传 self_wxids 过滤多设备回灌 IN 消息）
    scenes = rule_extract(messages, focus_msg_ids=focus_ids, self_wxids=self_wxids)

    # 空壳检测 + AI 兜底
    if _all_scenes_shell(scenes) and _has_part_text_in_window(messages, focus_ids):
        log.info("普通识别产出空壳 scene，强制走 AI 兜底 %s", log_tag)
        scenes = []

    # Step 2：普通识别没覆盖 → AI 兜底
    if not scenes:
        # 防"自己识别自己"：focus 里 IN 消息全是 self 的 → 跳过 AI
        focus_ins = [
            m for m in messages
            if m.direction == Message.DIR_IN
            and (focus_ids is None or m.id in focus_ids)
        ]
        if focus_ins and all(
            (m.sender_wxid and m.sender_wxid in (self_wxids or set()))
            or _looks_like_quote_reply(m.content or "")
            for m in focus_ins
        ):
            log.info("focus 全是 self 发的 IN 或报价话术，跳过 AI %s", log_tag)
            _progress_and_commit(conv_or_state, max(m.id for m in new_msgs))
            return

        chat_content = build_chat_content(
            messages, focus_msg_ids=focus_ids, include_hint=True,
        )
        if not build_empty_check(chat_content):
            _progress_and_commit(conv_or_state, max(m.id for m in new_msgs))
            return
        data = qq_client.extract_parts(chat_content)
        scenes = parse_scenarios(data)

    if not scenes:
        _progress_and_commit(conv_or_state, max(m.id for m in new_msgs))
        return

    dispatch_fn = commit_info["dispatch_fn"]
    try:
        rows = dispatch_fn(scenes)
    except Exception as e:
        log.exception("dispatch 异常 %s: %s", log_tag, e)
        _progress_and_commit(conv_or_state, max(m.id for m in new_msgs))
        return

    _progress_and_commit(conv_or_state, max(m.id for m in new_msgs))

    pending = [r for r in rows if r.status == QuoteInquiry.ST_PENDING]
    if pending:
        from backend.services.quote_pricing import price_inquiries
        price_inquiries(pending)
        from backend.services.quote_sender import auto_send_pending
        auto_send_pending([r for r in pending if r.status == QuoteInquiry.ST_PENDING])

    log.info(
        "自动报价分析 %s 场景=%d 状态=%s", log_tag, len(scenes),
        [QuoteInquiry.STATUS_LABELS.get(r.status) for r in rows],
    )


def analyze_conversation(conversation_id):
    """拉窗口 → 增量切分 → 普通识别 → AI 兜底 → 分流落表。调用方需持有 app_context。

    增量语义（2026-11-19 V2）：
    - conv.last_analyzed_msg_id 是"已处理到哪条消息"的进度条
    - 拉 10 条 → 按进度条切 (context_msgs, new_msgs)
    - 无 new_msgs → 直接跳过（没新消息）
    - 触发条件只看 new_msgs
    - rule_extract 传 focus=new_msgs 的 id（配件/号码只从新消息提）
    - AI 的 chat_content 加【历史】【新询价】标签 + 系统提示
    - 分析完成 → 进度条更新到 new_msgs 里最大的 id
    """
    conv = Conversation.query.filter_by(id=conversation_id, deleted_at=None).first()
    if conv is None:
        return
    cfg = merged_config(conv.openid)

    # 时间闸门：只拉 AI 开启时间之后的消息（闸门之前的历史消息不再参与分析）
    gate_dt = cfg.get("ai_enabled_at_dt")
    messages = fetch_recent_messages(conversation_id, min_time=gate_dt)
    if not messages:
        return

    # 增量切分
    context_msgs, new_msgs = split_by_progress(messages, conv.last_analyzed_msg_id)

    # 没有新消息 → 更新进度条到窗口里最大的 id，避免重复分析旧消息
    if not new_msgs:
        max_id = max(m.id for m in messages)
        if conv.last_analyzed_msg_id is None or max_id > conv.last_analyzed_msg_id:
            _progress_and_commit(conv, max_id)
        return

    # 取 self_wxids（巴博瑞所有设备的 wxid 集合，过滤多设备回灌 IN）
    from backend.services.devices import get_org_staff_wxids
    self_wxids = get_org_staff_wxids(conv.openid)

    focus_ids = _filter_focus_by_time(new_msgs)

    _analyze_phase(
        self_wxids=self_wxids,
        new_msgs=new_msgs,
        messages=messages,
        focus_ids=focus_ids,
        conv_or_state=conv,
        log_tag=f"conv={conversation_id}",
        dispatch_fn=lambda scenes: dispatch(conversation_id, scenes, cfg["parts_blacklist"]),
    )


def analyze_group(group_wxid, source="hook", caller_openid=None):
    """群级统一分析（跨 conv 合并 + 全局进度条）。

    source='hook'          → 钩子实时触发，focus 窗口 60min 锚点=最新 IN 时间
    source='sweep'         → 定时补漏，focus 窗口 60min 锚点=最新 IN 时间

    caller_openid          → 谁在调这个函数（设备 openid），用于发现 Leader 切换时
                             自动更新 quote_group_state.owner_device。sweep 场景下
                             不传（sweep 统一用当前 owner_device）。

    进度条用 quote_group_state.last_analyzed_msg_id（全局唯一、跨 conv 可比）。
    防重复：同一条 message.id 只会被拉到一次 → 自然只会被分析一次。
    """
    from backend.extensions import db
    from backend.models.quote_group_state import QuoteGroupState

    state = QuoteGroupState.query.get(group_wxid)
    if state is None:
        log.warning("analyze_group 无状态记录 group=%s，跳过", group_wxid[:25])
        return

    # Leader 切换自动感知：调用方 openid 和当前 owner_device 不同 → 更新
    if caller_openid and caller_openid != state.owner_device:
        log.info("analyze_group 发现 Leader 切换 owner %s → %s group=%s",
                 state.owner_device[:12], caller_openid[:12], group_wxid[:25])
        state.owner_device = caller_openid
        state.updated_at = datetime.utcnow()
        db.session.commit()

    # 找 owner_device 绑定的 conv（取设备配置用）
    owner_conv = Conversation.query.filter(
        Conversation.wxid == group_wxid,
        Conversation.openid == state.owner_device,
        Conversation.deleted_at.is_(None),
    ).first()
    if owner_conv is None:
        owner_conv = Conversation.query.filter(
            Conversation.wxid == group_wxid,
            Conversation.deleted_at.is_(None),
        ).first()
    if owner_conv is None:
        return

    cfg = merged_config(owner_conv.openid)
    gate_dt = cfg.get("ai_enabled_at_dt")

    # 跨 conv 拉消息（只拉进度条之后的新消息）
    messages = fetch_recent_messages_by_group(group_wxid, limit=50, min_time=gate_dt)
    messages = [m for m in messages if m.id > state.last_analyzed_msg_id]
    if not messages:
        log.info("analyze_group 无新消息 group=%s progress=%d",
                 group_wxid[:25], state.last_analyzed_msg_id)
        return

    # 取 self_wxids（巴博瑞所有设备的 wxid 集合，过滤多设备回灌 IN）
    from backend.services.devices import get_org_staff_wxids
    self_wxids = get_org_staff_wxids(owner_conv.openid)

    # 触发条件（传 self_wxids 过滤多设备回灌 IN）
    if not should_trigger(messages, self_wxids=self_wxids):
        state.last_analyzed_msg_id = max(m.id for m in messages)
        state.last_analyzed_at = datetime.utcnow()
        db.session.commit()
        return

    focus_ids = _filter_focus_by_time(messages)

    # Step 1：普通识别（传 self_wxids 过滤多设备回灌 IN）
    scenes = rule_extract(messages, focus_msg_ids=focus_ids, self_wxids=self_wxids)

    # 空壳检测 + AI 兜底（复用 analyze_conversation 的逻辑）
    if _all_scenes_shell(scenes) and _has_part_text_in_window(messages, focus_ids):
        log.info("analyze_group 普通识别空壳，强制 AI 兜底 group=%s", group_wxid[:25])
        scenes = []

    if not scenes:
        # 防"自己识别自己"：focus 里 IN 消息全是 self 发的 → 跳过 AI
        focus_ins = [
            m for m in messages
            if m.direction == Message.DIR_IN
            and (focus_ids is None or m.id in focus_ids)
        ]
        self_w = self_wxids or set()
        if focus_ins and all(
            (m.sender_wxid and m.sender_wxid in self_w)
            or _looks_like_quote_reply(m.content or "")
            for m in focus_ins
        ):
            log.info("analyze_group focus 全是 self 发的 IN 或报价话术，跳过 AI group=%s", group_wxid[:25])
            state.last_analyzed_msg_id = max(m.id for m in messages)
            state.last_analyzed_at = datetime.utcnow()
            db.session.commit()
            return

        chat_content = build_chat_content(
            messages, focus_msg_ids=focus_ids, include_hint=True,
        )
        if not build_empty_check(chat_content):
            state.last_analyzed_msg_id = max(m.id for m in messages)
            state.last_analyzed_at = datetime.utcnow()
            db.session.commit()
            return
        data = qq_client.extract_parts(chat_content)
        scenes = parse_scenarios(data)

    if not scenes:
        state.last_analyzed_msg_id = max(m.id for m in messages)
        state.last_analyzed_at = datetime.utcnow()
        db.session.commit()
        return

    # dispatch（conv_id 用 owner_conv.id，quote_inquiry 仍然绑定到某个 conv）
    try:
        rows = dispatch(owner_conv.id, scenes, cfg["parts_blacklist"])
    except Exception as e:
        log.exception("dispatch 异常 group=%s: %s", group_wxid[:25], e)
        state.last_analyzed_msg_id = max(m.id for m in messages)
        db.session.commit()
        return

    # 更新全局进度条
    state.last_analyzed_msg_id = max(m.id for m in messages)
    state.last_analyzed_at = datetime.utcnow()
    db.session.commit()

    # 后续：算价 + 自动发送（同单聊逻辑）
    pending = [r for r in rows if r.status == QuoteInquiry.ST_PENDING]
    if pending:
        from backend.services.quote_pricing import price_inquiries
        price_inquiries(pending)
        from backend.services.quote_sender import auto_send_pending
        auto_send_pending([r for r in pending if r.status == QuoteInquiry.ST_PENDING])

    log.info(
        "群级自动报价 group=%s 场景=%d 状态=%s progress=%d→%d",
        group_wxid[:25], len(scenes),
        [QuoteInquiry.STATUS_LABELS.get(r.status) for r in rows],
        state.last_analyzed_msg_id - (max(m.id for m in messages)),
        state.last_analyzed_msg_id,
    )
