"""自动报价分析核心：两种入口（单 conv vs 跨 conv 群级）。

模块分工：
  quote_utils.py    共享工具（focus 窗口、空壳检测、剥 VIN/OE）
  quote_analyzer.py 分析核心（analyze_conversation / analyze_group）
  quote_sweep.py    定时补漏（sweep_missed_quotes）
  auto_quote.py     入口层（资格判定、去抖、进程内状态）+ re-export 对外 API
"""
import logging
import re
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


def _attach_msg_id_to_scenes(scenes, messages, focus_ids):
    """给 scenes 补上 _msg_id（AI 兜底返回的没有这个字段）。

    rule_extract 路径在生成 scene 时已经显式 set 了 _msg_id。
    但 AI 兜底（extract_parts）返回的 scenes 不含 message.id——传给 AI 的
    chat_content 只带了时间/昵称/标签/内容，没传 id，AI 也回不出来。

    策略（从精确到宽松）：
      1. scene.inquiry_content 是某条 IN 消息 content 的子串 → 精确命中
      2. scene 的 OE 号（6+位数字）在某条 IN 消息里也能找到 → OE 匹配
      3. 以上都找不到 → 关联到 focus IN 中 id 最小的那条（最早的新询价）

    同一条消息被多个 scene 关联是允许的（一条消息可拆成多个 scene）。
    """
    if not scenes:
        return scenes

    # focus 里的 IN 消息（候选池）
    focus_ins = [
        m for m in messages
        if m.direction == Message.DIR_IN
        and (focus_ids is None or m.id in focus_ids)
    ]
    # 没有 focus IN → 退回全窗口 IN 消息
    candidates = focus_ins or [m for m in messages if m.direction == Message.DIR_IN]
    if not candidates:
        return scenes

    def _norm(s):
        return re.sub(r'\s+', '', (s or ''))

    # 去中文字符（保留英文/数字/符号），用于"加了修饰词但核心不变"的场景匹配
    _CHINESE_RE = re.compile(r'[\u4e00-\u9fff]')

    def _strip_cn(s):
        return _CHINESE_RE.sub('', _norm(s or ''))

    for s in scenes:
        if s.get('_msg_id'):
            continue  # rule_extract 已经加过了

        ic_norm = _norm(s.get('inquiry_content'))
        matched = None

        # 1. 子串匹配（双向）
        if ic_norm:
            for m in candidates:
                m_norm = _norm(m.content)
                if ic_norm and (ic_norm in m_norm or m_norm in ic_norm):
                    matched = m
                    break

        # 2. 去中文后子串匹配（scene 带中文修饰词，消息只写核心码）
        if matched is None and ic_norm:
            ic_nocn = _strip_cn(s.get('inquiry_content'))
            if ic_nocn and len(ic_nocn) >= 2:  # 太短的纯符号不匹配
                for m in candidates:
                    m_nocn = _strip_cn(m.content)
                    if m_nocn and (ic_nocn in m_nocn or m_nocn in ic_nocn):
                        matched = m
                        break

        # 3. OE 号匹配（scene 的 6+ 位数字在某条消息里也存在）
        if matched is None and ic_norm:
            scene_digits = set(re.findall(r'\d{6,}', ic_norm))
            if scene_digits:
                for m in candidates:
                    msg_digits = set(re.findall(r'\d{6,}', _norm(m.content)))
                    if scene_digits & msg_digits:
                        matched = m
                        break

        # 4. 兜底：最早的 focus IN 消息
        if matched is None:
            matched = min(candidates, key=lambda m: m.id)

        s['_msg_id'] = matched.id

    return scenes


def _filter_ai_quote_reply(scenes):
    """AI 兜底可能把报价话术当成询价 → 过滤掉（复用 rule_extract 已有的价格标记正则）。

    现有 _looks_like_quote_reply 只在"消息级别"做过滤（整条消息是报价话术才跳过），
    但 AI 兜底返回的 scene 可能把客户发来的报价转发文本、或者多消息拼接片段里的
    报价话术当成询价返回——这些 scene 的 inquiry_content 里含 ¥/￥+数字，
    但原始单条消息本身不是完整报价话术，所以消息级过滤漏过了。
    这里在 dispatch 前再兜一次 scene 级过滤。
    """
    kept, filtered = [], []
    for s in scenes:
        if _looks_like_quote_reply(s.get('inquiry_content') or ''):
            filtered.append(s)
        else:
            kept.append(s)
    if filtered:
        log.info(
            "AI 兜底过滤掉 %d 条报价话术场景 inquiry_content=%s",
            len(filtered), [s.get('inquiry_content', '')[:40] for s in filtered[:3]],
        )
    return kept


# ---------- 兜底资格检查 ----------

def _check_auto_quote_enabled(wxid, scope, openid=None):
    """检查指定联系人/群的 auto_quote_enabled 开关。

    查 ContactRemarkConfig：scope_type + target_wxid + openid 精确命中；
    openid 为空或没匹配 → 兼容迁移过渡（openid 为 NULL 的旧行）。
    完全无记录或开关值为 False → 返回 False。
    """
    from backend.models.contact_remark_config import ContactRemarkConfig
    q = ContactRemarkConfig.query.filter_by(
        scope_type=scope, target_wxid=wxid, deleted_at=None,
    )
    row = None
    if openid:
        row = q.filter(ContactRemarkConfig.openid == openid).first()
    if row is None:
        row = q.filter(ContactRemarkConfig.openid.is_(None)).first()
    return bool(row.auto_quote_enabled) if row else False


def _is_group_auto_quote_on(group_wxid, owner_device_openid=None):
    """群级 auto_quote_enabled：scope=group + target_wxid。"""
    return _check_auto_quote_enabled(group_wxid, "group", owner_device_openid)


def _is_user_auto_quote_on(user_wxid, openid=None):
    """单聊联系人 auto_quote_enabled：scope=user + target_wxid。"""
    return _check_auto_quote_enabled(user_wxid, "user", openid)


def _progress_and_commit(conv_or_state, max_new_id):
    """统一推进进度条并 commit（单聊 conv / 群聊 state 通用）。

    - last_analyzed_msg_id：所有进度条对象都有
    - last_analyzed_at：QuoteGroupState 才有，Conversation 没有 → hasattr 兜底
    """
    from backend.extensions import db
    conv_or_state.last_analyzed_msg_id = max_new_id
    if hasattr(conv_or_state, "last_analyzed_at"):
        conv_or_state.last_analyzed_at = datetime.utcnow()
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()


def _analyze_phase(self_wxids, new_msgs, messages, focus_ids, conv_or_state, log_tag, **commit_info):
    """共享分析主流程（should_trigger → rule_extract → AI 兜底 → dispatch → 发价）。"""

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

    # 后处理：补上 _msg_id（AI 兜底没有） + 过滤报价话术
    scenes = _attach_msg_id_to_scenes(scenes, messages, focus_ids)
    scenes = _filter_ai_quote_reply(scenes)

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

    # === 兜底资格检查（2026-12-05） ===
    # sweep_missed_quotes 直接调 analyze_group 会绕过 is_eligible，
    # 因此分析器内部必须自给自足检查两层开关。
    scope = "group" if conv.chat_type == Conversation.CHAT_GROUP else "user"
    if not _check_auto_quote_enabled(conv.wxid, scope, conv.openid):
        log.info("analyze_conversation 跳过：联系人级自动报价未开启 conv=%s", conversation_id)
        return

    cfg = merged_config(conv.openid)
    if not cfg["ai_enabled"]:
        log.info("analyze_conversation 跳过：设备级 AI 未开启 conv=%s", conversation_id)
        return
    # === 兜底资格检查 end ===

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

    # === 兜底资格检查（2026-12-05） ===
    # sweep_missed_quotes 直接调此函数会绕过 is_eligible，
    # 因此分析器内部必须自给自足检查两层开关。
    if not _check_auto_quote_enabled(group_wxid, "group", owner_conv.openid):
        log.info("analyze_group 跳过：群级自动报价未开启 group=%s", group_wxid[:25])
        return
    if not cfg["ai_enabled"]:
        log.info("analyze_group 跳过：设备级 AI 未开启 group=%s", group_wxid[:25])
        return
    # === 兜底资格检查 end ===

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

    focus_ids = _filter_focus_by_time(messages)

    _analyze_phase(
        self_wxids=self_wxids,
        new_msgs=messages,
        messages=messages,
        focus_ids=focus_ids,
        conv_or_state=state,
        log_tag=f"group={group_wxid[:25]}",
        dispatch_fn=lambda scenes: dispatch(owner_conv.id, scenes, cfg["parts_blacklist"]),
    )
