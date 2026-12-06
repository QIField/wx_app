"""会话与聊天记录 API：给前端读库（都过滤软删除）。

多设备：工作台一次只看一个聊天账号——列表类接口按 ?openid=（默认第一个
绑定设备）过滤；归属校验按"当前登录人全部绑定设备"（同账号数据互通，
跨账号严格隔离）。未绑定设备的账号看到的列表为空。
"""
import time

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select

from backend.extensions import db
from backend.models.contact import Contact
from backend.models.contact_remark_config import (
    SCOPE_GROUP,
    SCOPE_USER,
    ContactRemarkConfig,
)
from backend.models.conversation import Conversation
from backend.models.group_member import GroupMember
from backend.models.message import Message
from backend.services import anonymize, conversations as conversation_service
from backend.services.auth import require_role
from backend.services.devices import active_openid_for, user_openids
from backend.services.pinyin import (
    full_pinyin,
    initials as pinyin_initials,
    pinyin_all,
    pinyin_tokens,
)
from backend.services.quote_media import apply_media_map, with_media_id, with_media_ids
from backend.sync import group_member

bp = Blueprint("conversations", __name__)

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


def _my_openids():
    """当前登录人绑定的全部设备标识；未绑定为空列表。"""
    return user_openids(g.current_user.id)


def _active_openid():
    """?openid= 选当前设备；未传默认第一个绑定。返回 (openid, 错误响应)。"""
    openid, err = active_openid_for(g.current_user, request.args.get("openid"))
    if err:
        msg, status = err
        return None, (jsonify(code=status, msg=msg), status)
    return openid, None


def _my_conversation(conversation_id):
    """取属于当前登录人任一绑定设备的会话；跨账号/已删除的会话当不存在。"""
    openids = _my_openids()
    if not openids:
        return None
    return (
        Conversation.query.filter(
            Conversation.id == conversation_id,
            Conversation.deleted_at.is_(None),
            Conversation.openid.in_(openids),
        ).first()
    )


@bp.get("/api/conversations")
@require_role()
def list_conversations():
    """会话列表：当前设备内 置顶优先，其余按最后消息时间倒序（NULL 排最后）。"""
    _t0 = time.perf_counter()
    my_openids = _my_openids()
    if not my_openids:
        return jsonify(code=0, msg="success", data=[])
    openid, err = _active_openid()
    if err:
        return err
    _t1 = time.perf_counter()

    rows = (
        Conversation.query.filter(
            Conversation.deleted_at.is_(None),
            Conversation.openid == openid,
        )
        .order_by(
            Conversation.pinned.desc(),
            Conversation.last_msg_at.is_(None).asc(),
            Conversation.last_msg_at.desc(),
        )
        .all()
    )
    _t2 = time.perf_counter()

    remarks = _batch_conv_remarks(rows)
    _t2b = time.perf_counter()
    contact_ids = _batch_conv_contact_ids(rows)
    _t3 = time.perf_counter()

    # 拼音预计算：收集所有唯一 name → 用 pinyin_all 一次拿三元组，避免 3 次独立 lazy_pinyin
    _pn0 = time.perf_counter()
    names_seen = {}  # name -> (py_all, py_toks, py_init)
    for c in rows:
        scope = _scope_of(c)
        rn = (remarks.get((scope, c.wxid)) or "").strip()
        n = rn or anonymize.resolved_name(c.name, c.wxid)
        if n and n not in names_seen:
            names_seen[n] = pinyin_all(n)  # 一次调用，三个结果都有
    _pn1 = time.perf_counter()

    _aj0 = time.perf_counter()
    # 用 _timing 收集每条内部耗时，最后汇总各段累计
    _timings = []
    data = []
    for c in rows:
        _t = {}
        data.append(_conv_json(c, remarks, contact_ids, skip_contact_fallback=True,
                               pinyin_cache=names_seen, _timing=_t))
        _timings.append(_t)
    _t4 = time.perf_counter()

    # 汇总各子步骤累计耗时
    _sum = lambda k: sum(t.get(k, 0) for t in _timings)
    _n = len(_timings) or 1
    resolve_t = round(_sum("resolve_name_ms"), 1)
    contact_t = round(_sum("contact_query_ms"), 1)
    pinyin_t = round(_sum("pinyin_ms"), 1)
    hmac_t = round(_sum("hmac_ms"), 1)
    build_t = round(_sum("build_dict_ms"), 1)
    per_row = round((_t4 - _aj0) * 1000 / _n, 2) if _timings else 0.0

    _ms = lambda a, b: round((b - a) * 1000, 1)
    current_app.logger.info(
        f"[perf] list_conversations openid={openid[:8]} resolve={_ms(_t0,_t1)}ms "
        f"query={_ms(_t1,_t2)}ms remarks={_ms(_t2,_t2b)}ms contacts={_ms(_t2b,_t3)}ms "
        f"pinyin_pre={_ms(_pn0,_pn1)}ms(unique={len(names_seen)}) "
        f"assemble={_ms(_aj0,_t4)}ms(n={len(data)},avg={per_row}ms/row) "
        f"[resolve_name={resolve_t} contact_query={contact_t} pinyin={pinyin_t} "
        f"hmac={hmac_t} build_dict={build_t}] "
        f"total={_ms(_t0,_t4)}ms"
    )
    return jsonify(code=0, msg="success", data=data)


@bp.post("/api/conversations")
@require_role()
def open_conversation():
    """主动发起会话：按 contact_id 建/取会话（前端不传 wxid——脱敏契约）。

    body: {"contact_id": 123, "chat_type": 1|2}；?openid= 选设备，默认第一个绑定。
    contact_id 是通讯录条目的 id（Contact 行号）；通讯录未同步到的老会话补集，
    该 id 是会话行号，回退按会话反查。已存在直接返回，没有则新建。
    """
    if not _my_openids():
        return jsonify(code=400, msg="当前账号未绑定微信设备"), 400
    openid, err = _active_openid()
    if err:
        return err

    body = request.get_json(silent=True) or {}
    contact_id = body.get("contact_id")
    try:
        chat_type = int(body.get("chat_type"))
    except (TypeError, ValueError):
        chat_type = 0
    if not contact_id or chat_type not in (Conversation.CHAT_SINGLE, Conversation.CHAT_GROUP):
        return jsonify(code=400, msg="contact_id 与 chat_type（1单聊/2群聊）必填且合法"), 400

    wxid = _resolve_contact_wxid(contact_id, openid, chat_type)
    if not wxid:
        return jsonify(code=404, msg="通讯录中没有该联系人"), 404

    conv = conversation_service.get_or_create(openid, wxid, chat_type)
    db.session.commit()
    return jsonify(code=0, msg="success", data=_conv_json(conv))


def _resolve_contact_wxid(contact_id, openid, chat_type):
    """条目 id → wxid：正数 Contact 行优先，负数（补集）按 -id 反查会话行（均限当前设备）。

    负号约定见 contacts._conv_contact_json：两套自增 id 靠符号隔离，
    否则 conv id 撞 contact id 时会发错人。
    """
    if contact_id < 0:
        conv = Conversation.query.filter(
            Conversation.id == -contact_id,
            Conversation.openid == openid,
            Conversation.chat_type == chat_type,
            Conversation.deleted_at.is_(None),
        ).first()
        return conv.wxid if conv else None
    contact_type = (
        Contact.TYPE_FRIEND if chat_type == Conversation.CHAT_SINGLE else Contact.TYPE_GROUP
    )
    contact = Contact.query.filter_by(
        id=contact_id, openid=openid, type=contact_type, deleted_at=None
    ).first()
    if contact:
        return contact.wxid
    conv = Conversation.query.filter(
        Conversation.id == contact_id,
        Conversation.openid == openid,
        Conversation.chat_type == chat_type,
        Conversation.deleted_at.is_(None),
    ).first()
    return conv.wxid if conv else None


@bp.patch("/api/conversations/<int:conversation_id>")
@require_role()
def update_conversation(conversation_id):
    """会话操作：置顶 / 标为已读·未读 / 消息免打扰。

    body: {"pinned": 0|1} 和/或 {"read": true|false} 和/或 {"muted": 0|1}。
    read=true 清零未读数；read=false 标为未读（未读数记 1，微信同款）。
    未读必须落库，否则重拉列表会把旧的未读数盖回来（前端红点反复出现）。
    """
    conv = _my_conversation(conversation_id)
    if conv is None:
        return jsonify(code=404, msg="会话不存在"), 404

    body = request.get_json(silent=True) or {}
    changed = False

    def _flag(key):
        """0/1 小整型标记（pinned/muted）解析：合法返回值，非法返回 None。"""
        try:
            v = int(body[key])
        except (TypeError, ValueError):
            return None
        return v if v in (0, 1) else None

    for key in ("pinned", "muted"):
        if key in body:
            value = _flag(key)
            if value is None:
                return jsonify(code=400, msg=f"{key} 仅支持 0/1"), 400
            setattr(conv, key, value)
            changed = True

    if "read" in body:
        if not isinstance(body["read"], bool):
            return jsonify(code=400, msg="read 仅支持 true/false"), 400
        conv.unread_count = 0 if body["read"] else 1
        if body["read"]:
            conv.last_read_at = db.func.now()
        changed = True

    if not changed:
        return jsonify(code=400, msg="没有可更新的字段"), 400

    db.session.commit()
    return jsonify(code=0, msg="success", data=_conv_json(conv))


def _fetch_conversation_page(conversation_id, openids, page_size, before_id=None, after_id=None):
    """会话归属校验 + 消息一页合并为一次 SQL 往返（远程库每次往返 25~35ms）。

    排序以 create_time 为主（真实发送时间），id 为次排序（同时间戳时稳定有序）。
    翻页方向：
      - before_id：拿更早一页（滚到顶触发）
      - after_id：拿更晚一页（滚到底触发，定位场景补齐上下文时用）
      - 两者都不传：拿最新的一页
    两者同时传时 after_id 优先（冲突场景取更晚）。

    返回 (conv, rows, timing)；rows 按时间正序（list_messages 里会反转）；
    conv 为 None 表示归属未命中（跨账号/已删除/无消息兜底交给调用方）。
    timing 是 dict，含 anchor_ms（游标定位）、query_ms（主查询）、total_ms。
    """
    _s0 = time.perf_counter()
    conv, rows = None, []
    timing = {"anchor_ms": 0.0, "query_ms": 0.0}
    if not openids:
        timing["total_ms"] = (time.perf_counter() - _s0) * 1000
        return conv, rows, timing
    mq = (
        select(Conversation, Message)
        .join(Message, Message.conversation_id == Conversation.id)
        .where(
            Conversation.id == conversation_id,
            Conversation.deleted_at.is_(None),
            Conversation.openid.in_(openids),
            Message.deleted_at.is_(None),
        )
    )
    if after_id:
        # after_id 方向：拿比锚点更晚的一页（升序 limit）
        _ta0 = time.perf_counter()
        anchor = db.session.query(Message.create_time, Message.id).filter(
            Message.id == after_id,
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
        ).first()
        timing["anchor_ms"] = (time.perf_counter() - _ta0) * 1000
        if anchor is not None:
            anchor_time, anchor_id = anchor
            mq = mq.where(
                (Message.create_time > anchor_time)
                | ((Message.create_time == anchor_time) & (Message.id > anchor_id))
            )
        _tq0 = time.perf_counter()
        pairs = db.session.execute(
            mq.order_by(Message.create_time.asc(), Message.id.asc()).limit(page_size)
        ).all()
        timing["query_ms"] = (time.perf_counter() - _tq0) * 1000
        if pairs:
            conv, rows = pairs[0][0], [p[1] for p in pairs]
        timing["total_ms"] = (time.perf_counter() - _s0) * 1000
        return conv, rows, timing

    if before_id:
        # before_id 方向：拿比锚点更早的一页（降序 limit 后调用方会 reverse）
        _ta0 = time.perf_counter()
        anchor = db.session.query(Message.create_time, Message.id).filter(
            Message.id == before_id,
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
        ).first()
        timing["anchor_ms"] = (time.perf_counter() - _ta0) * 1000
        if anchor is not None:
            anchor_time, anchor_id = anchor
            mq = mq.where(
                (Message.create_time < anchor_time)
                | ((Message.create_time == anchor_time) & (Message.id < anchor_id))
            )
    _tq0 = time.perf_counter()
    pairs = db.session.execute(
        mq.order_by(Message.create_time.desc(), Message.id.desc()).limit(page_size)
    ).all()
    timing["query_ms"] = (time.perf_counter() - _tq0) * 1000
    if pairs:
        conv, rows = pairs[0][0], [p[1] for p in pairs]
    timing["total_ms"] = (time.perf_counter() - _s0) * 1000
    return conv, rows, timing


@bp.get("/api/conversations/<int:conversation_id>/messages")
@require_role()
def list_messages(conversation_id):
    """聊天记录：时间正序，支持双向翻页游标。

    Query params:
        page_size   可选，默认 50，最大 200
        before_id   可选，往前翻（拿比这个 id 更早的一页）
        after_id    可选，往后翻（拿比这个 id 更晚的一页）；同时传 after_id 优先
                    两者都不传 → 拿最新一页

    返回:
        conversation  会话快照
        messages      时间正序的一页消息
        next_before_id  往前翻的游标（没有更早的了为 null）
        next_after_id   往后翻的游标（没有更晚的了为 null）
                        首次打开（不带任何翻页参数）时 after_id=null，
                        因为最新一页后面没东西了；翻页时各自独立计算。
    """
    _t0 = time.perf_counter()
    page_size = request.args.get("page_size", DEFAULT_PAGE_SIZE, type=int)
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    before_id = request.args.get("before_id", type=int)
    after_id = request.args.get("after_id", type=int)

    conv, rows, db_timing = _fetch_conversation_page(
        conversation_id, _my_openids(), page_size, before_id, after_id
    )
    _t_db = time.perf_counter()

    fallback_ms = 0.0
    if conv is None:
        # 无消息会话的罕见路径：单独补查归属（跨账号仍当不存在）
        _f0 = time.perf_counter()
        conv = _my_conversation(conversation_id)
        fallback_ms = (time.perf_counter() - _f0) * 1000
        if conv is None:
            return jsonify(code=404, msg="会话不存在"), 404

    # before_id / 无游标 → rows 是降序取的，翻正序；
    # after_id → 升序取的，已经是正序，不再翻转
    _r0 = time.perf_counter()
    if not after_id:
        rows.reverse()
    reverse_ms = (time.perf_counter() - _r0) * 1000

    # 群消息发言人资料：存库是 wxid 原文，展示时实时关联群成员名册（单聊返回空映射）
    _sm0 = time.perf_counter()
    sender_map = group_member.sender_map_for(conv, [m.sender_wxid for m in rows])
    sender_map_ms = (time.perf_counter() - _sm0) * 1000

    # 双向游标：独立算
    # next_before_id = 本页最老那条的 id（有更早的可往前翻），空 list 时 None
    # next_after_id  取决于当前翻页方向：
    #   - 无游标（首次打开）: 已经是最新一页 → next_after_id=null
    #   - before_id 翻页:     本页最新那条的 id（会话里可能还有更晚的没加载）
    #   - after_id 翻页:      继续往后翻的游标（本页最新那条）
    _c0 = time.perf_counter()
    if not rows:
        next_before_id = None
        next_after_id = None
    else:
        next_before_id = rows[0].id if len(rows) == page_size else None
        if after_id is None and before_id is None:
            # 首次打开 → 最新一页，后面没有
            next_after_id = None
        else:
            # 翻页场景 → 本页最后一条 id 作为继续往后翻的游标
            next_after_id = rows[-1].id if len(rows) == page_size else None
    cursor_ms = (time.perf_counter() - _c0) * 1000

    _cj0 = time.perf_counter()
    conv_timing = {}
    conv_json = _conv_json(conv, _timing=conv_timing)
    conv_json_ms = (time.perf_counter() - _cj0) * 1000
    conv_contact_query_ms = conv_timing.get("contact_query_ms", 0.0)
    conv_pinyin_ms = conv_timing.get("pinyin_ms", 0.0)

    # 引用媒体 ID 批量预查询：一次 IN 替代 N 次单查（原来 wm=748ms → 现在 <5ms）
    _mp0 = time.perf_counter()
    media_map = with_media_ids(rows)
    media_batch_ms = (time.perf_counter() - _mp0) * 1000

    # 调用 _msg_json 时逐累计 sender_view / media_map 分段耗时
    _sm0 = time.perf_counter()
    msg_json_list, sv_total_ms, wm_total_ms = [], 0.0, 0.0
    for m in rows:
        per = {}
        msg_json_list.append(_msg_json(m, sender_map, _timing=per, media_map=media_map))
        sv_total_ms += per.get("sv_ms", 0.0)
        wm_total_ms += per.get("wm_ms", 0.0)
    msg_json_ms = (time.perf_counter() - _sm0) * 1000

    quotes = sum(1 for m in rows if (m.payload or {}).get("quote"))
    _t2 = time.perf_counter()

    # 把 ORM 对象转成纯 dict 后再返回，避免 jsonify 期间 lazy loading / 会话残留
    response_data = {
        "conversation": conv_json,
        "messages": msg_json_list,
        "next_before_id": next_before_id,
        "next_after_id": next_after_id,
        "_perf": {
            "total_ms": round((_t2 - _t0) * 1000, 1),
            "db_total_ms": round((_t_db - _t0) * 1000, 1),
            "anchor_ms": round(db_timing["anchor_ms"], 1),
            "query_ms": round(db_timing["query_ms"], 1),
            "fallback_ms": round(fallback_ms, 1),
            "reverse_ms": round(reverse_ms, 1),
            "sender_map_ms": round(sender_map_ms, 1),
            "cursor_ms": round(cursor_ms, 1),
            "conv_json_ms": round(conv_json_ms, 1),
            "conv_contact_ms": round(conv_contact_query_ms, 1),
            "conv_pinyin_ms": round(conv_pinyin_ms, 1),
            "msg_json_ms": round(msg_json_ms, 1),
            "media_batch_ms": round(media_batch_ms, 1),
            "m_sender_view_ms": round(sv_total_ms, 1),
            "m_with_media_id_ms": round(wm_total_ms, 1),
            "n": len(rows),
            "quotes": quotes,
        },
    }
    _t3 = time.perf_counter()
    resp = jsonify(code=0, msg="success", data=response_data)
    _t4 = time.perf_counter()
    current_app.logger.info(
        f"[perf] list_messages conv={conversation_id} "
        f"build_resp={round((_t3-_t2)*1000,1)}ms "
        f"jsonify={round((_t4-_t3)*1000,1)}ms "
        f"n={len(rows)} quotes={quotes}"
    )
    return resp


@bp.get("/api/conversations/<int:conversation_id>/locate/<int:message_id>")
@require_role()
def locate_message(conversation_id, message_id):
    """定位消息：一次 SQL 窗口查询拿到目标 + 前后 ctx 条上下文。

    前端定位聊天气泡专用，替代"循环翻页直到找到"的串行方案（串行翻 40 页才能
    命中目标场景，本接口只跑 1 次 SQL，快一个数量级）。

    Query params:
        ctx  可选，前后各取多少条上下文，默认 30

    返回:
        conversation   会话快照
        messages       时间正序 [before...target...after...]，
                       总共 2*ctx + 1 条（边界时可能更少）
        target_index   目标消息在 messages 里的下标，前端硬跳用
        next_before_id 如果还有更早可翻 → 本页首条 id；否则 null
        next_after_id  如果还有更晚可翻 → 本页末条 id；否则 null
    """
    ctx = request.args.get("ctx", 30, type=int)
    ctx = max(1, min(ctx, MAX_PAGE_SIZE // 2))

    # 先纯按 message_id 反查这条消息真实属于哪个会话（不信任前端传来的 conv_id）。
    # 已观察到 HistoryDialog 跨会话搜索时 item.convId 可能错绑，
    # 而 QuoteCard 的 message_id 也可能和它自己归属的 conv_id 不一致。
    real_conv_id = db.session.query(Message.conversation_id).filter(
        Message.id == message_id,
    ).scalar()
    if real_conv_id is None:
        current_app.logger.warning("[locate] message#%d 在全库不存在", message_id)
        return jsonify(code=404, msg="消息不存在"), 404
    if real_conv_id != conversation_id:
        current_app.logger.info(
            "[locate] conv_id 自动修正：请求 %s → 真实 %s（message#%d）",
            conversation_id, real_conv_id, message_id,
        )
        conversation_id = real_conv_id

    conv = _my_conversation(conversation_id)
    if conv is None:
        return jsonify(code=404, msg="会话不存在"), 404

    # 找目标消息本身（同时拿到 create_time 做翻页锚点）
    target = db.session.query(Message.create_time, Message.id).filter(
        Message.id == message_id,
        Message.conversation_id == conversation_id,
        Message.deleted_at.is_(None),
    ).first()
    if target is None:
        return jsonify(code=404, msg="消息不存在（已撤回或软删）"), 404
    anchor_time, anchor_id = target

    # 往更早方向查 ctx 条
    before_rows = (
        Message.query.filter(
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
            (Message.create_time < anchor_time)
            | ((Message.create_time == anchor_time) & (Message.id < anchor_id)),
        )
        .order_by(Message.create_time.desc(), Message.id.desc())
        .limit(ctx)
        .all()
    )
    # 往更晚方向查 ctx 条
    after_rows = (
        Message.query.filter(
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
            (Message.create_time > anchor_time)
            | ((Message.create_time == anchor_time) & (Message.id > anchor_id)),
        )
        .order_by(Message.create_time.asc(), Message.id.asc())
        .limit(ctx)
        .all()
    )

    target_row = Message.query.filter(Message.id == message_id).first()
    sender_map = group_member.sender_map_for(
        conv, [m.sender_wxid for m in before_rows + [target_row] + after_rows if m]
    )

    before_json = [_msg_json(m, sender_map) for m in reversed(before_rows)]
    target_json = _msg_json(target_row, sender_map) if target_row else None
    after_json = [_msg_json(m, sender_map) for m in after_rows]

    messages = before_json + ([target_json] if target_json else []) + after_json
    target_index = len(before_json)

    # 双向游标：
    # next_before_id = 如果 before_rows 恰好是 ctx 条 → 说明可能还有更早的，本页首条 id
    # next_after_id  = 如果 after_rows 恰好是 ctx 条 → 说明可能还有更晚的，本页末条 id
    next_before_id = messages[0]["id"] if len(before_rows) == ctx and messages else None
    next_after_id = messages[-1]["id"] if len(after_rows) == ctx and messages else None

    return jsonify(code=0, msg="success", data={
        "conversation": _conv_json(conv),
        "messages": messages,
        "target_index": target_index,
        "next_before_id": next_before_id,
        "next_after_id": next_after_id,
    })


@bp.get("/api/conversations/<int:conversation_id>/jump_unread")
@require_role()
def jump_unread(conversation_id):
    """跳到未读：按 unread_count 倒数算出目标消息 id，复用 locate 的 ctx 窗口返回。

    前端从 conv.unread_count 拿到 count 传给后端（WS 期间后端权威、前端可能过期）。
    返回结构和 locate 完全一致，前端可以用同一条替换+硬跳+高亮的流水线。

    Query params:
        count  必填，倒数第 N 条（= conv.unread_count 的实时值）
        ctx    可选，前后各取多少条上下文，默认 25（总共 50 条，和 list_messages page_size 对齐）
    """
    count = request.args.get("count", type=int)
    if not count or count <= 0:
        return jsonify(code=400, msg="count 必须是正整数"), 400
    ctx = request.args.get("ctx", 25, type=int)
    ctx = max(1, min(ctx, MAX_PAGE_SIZE // 2))

    conv = _my_conversation(conversation_id)
    if conv is None:
        return jsonify(code=404, msg="会话不存在"), 404

    # 算"倒数第 count 条未读"：只数 DIR_IN（对方发的），和 unread_count 口径对齐
    target_row = (
        Message.query.filter(
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
            Message.direction == Message.DIR_IN,
        )
        .order_by(Message.id.desc())
        .offset(count - 1)
        .first()
    )
    if target_row is None:
        # count 比会话全部消息数还大——退化成贴底（前端 fallback stickBottom）
        return jsonify(code=404, msg="未读数量超过消息总数"), 404

    # 复用 locate_message 的"按 id 取前后 ctx 条"逻辑
    anchor_time, anchor_id = target_row.create_time, target_row.id

    before_rows = (
        Message.query.filter(
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
            (Message.create_time < anchor_time)
            | ((Message.create_time == anchor_time) & (Message.id < anchor_id)),
        )
        .order_by(Message.create_time.desc(), Message.id.desc())
        .limit(ctx)
        .all()
    )
    after_rows = (
        Message.query.filter(
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
            (Message.create_time > anchor_time)
            | ((Message.create_time == anchor_time) & (Message.id > anchor_id)),
        )
        .order_by(Message.create_time.asc(), Message.id.asc())
        .limit(ctx)
        .all()
    )

    sender_map = group_member.sender_map_for(
        conv, [m.sender_wxid for m in before_rows + [target_row] + after_rows if m]
    )

    before_json = [_msg_json(m, sender_map) for m in reversed(before_rows)]
    target_json = _msg_json(target_row, sender_map)
    after_json = [_msg_json(m, sender_map) for m in after_rows]

    messages = before_json + [target_json] + after_json
    target_index = len(before_json)

    next_before_id = messages[0]["id"] if len(before_rows) == ctx and messages else None
    next_after_id = messages[-1]["id"] if len(after_rows) == ctx and messages else None

    return jsonify(code=0, msg="success", data={
        "conversation": _conv_json(conv),
        "messages": messages,
        "target_index": target_index,
        "next_before_id": next_before_id,
        "next_after_id": next_after_id,
    })


@bp.get("/api/conversations/<int:conversation_id>/members")
@require_role()
def list_members(conversation_id):
    """群成员名册：输入框 @提及 选择器的数据源。

    脱敏契约：只给行号 id，不下发 wxid；全拼/首字母由后端 pypinyin 预算，
    前端一次取回即可本地过滤，打字过程中不再请求（零延迟）。
    单聊没有名册，返回空列表而不是报错，前端据此不弹选择层。
    """
    conv = _my_conversation(conversation_id)
    if conv is None:
        return jsonify(code=404, msg="会话不存在"), 404
    if conv.chat_type != Conversation.CHAT_GROUP:
        return jsonify(code=0, msg="success", data={"list": [], "total": 0})

    rows = GroupMember.query.filter_by(
        openid=conv.openid, chatroom_wxid=conv.wxid, deleted_at=None,
    ).all()
    items = [_member_json(m) for m in rows]
    # 昵称未解析（拼音为空）的排最后，其余按全拼字典序
    items.sort(key=lambda x: (not x["pinyin"], x["pinyin"] or x["alias"]))
    return jsonify(code=0, msg="success", data={"list": items, "total": len(items)})


def _member_json(m):
    """群成员出参：昵称/头像走现有脱敏规则，附全拼与首字母供 @ 搜索。

    展示优先级：GroupMember.member_remark > GroupMember.nickname > 匿名标识。
    """
    display = m.member_remark if (m.member_remark or "").strip() else m.nickname
    name = anonymize.resolved_name(display, m.wxid)
    return {
        "id": m.id,
        "name": name,
        "avatar": anonymize.avatar_or_none(name, m.avatar),
        "alias": anonymize.alias_of(m.wxid),
        "pinyin": full_pinyin(name),
        "pinyin_toks": pinyin_tokens(name),
        "initials": pinyin_initials(name),
    }


def _batch_conv_remarks(convs):
    """批量查 ContactRemarkConfig → {(scope_type, wxid): remark_name}。

    设备维度（2026-11-25）：convs 都在同一设备（openid 全部相同），
    按 convs[0].openid 精确命中该设备的行；没行时 fallback NULL 行。
    """
    if not convs:
        return {}
    openid = convs[0].openid  # 同设备会话 openid 全部相同
    wxids = [c.wxid for c in convs]
    q = ContactRemarkConfig.query.filter(
        ContactRemarkConfig.target_wxid.in_(wxids),
        ContactRemarkConfig.deleted_at.is_(None),
    )
    rows = q.filter(ContactRemarkConfig.openid == openid).all() if openid else []
    if not rows and openid:
        rows = q.filter(ContactRemarkConfig.openid.is_(None)).all()
    return {(rc.scope_type, rc.target_wxid): (rc.remark_name or "") for rc in rows}


def _batch_conv_contact_ids(convs):
    """批量查 Contact → (openid, wxid, type): id。一次 SQL 兜住 N 个会话的 contact_id，避免 N+1。"""
    if not convs:
        return {}
    openid = convs[0].openid  # 同一设备内 openid 全部相同
    single_wxids = [c.wxid for c in convs if c.chat_type == Conversation.CHAT_SINGLE]
    group_wxids = [c.wxid for c in convs if c.chat_type == Conversation.CHAT_GROUP]
    if not single_wxids and not group_wxids:
        return {}
    rows = Contact.query.filter(
        Contact.openid == openid,
        Contact.deleted_at.is_(None),
        db.or_(
            db.and_(Contact.type == Contact.TYPE_FRIEND, Contact.wxid.in_(single_wxids)) if single_wxids else db.false(),
            db.and_(Contact.type == Contact.TYPE_GROUP, Contact.wxid.in_(group_wxids)) if group_wxids else db.false(),
        ),
    ).all()
    return {(openid, r.wxid, r.type): r.id for r in rows}


def _scope_of(conv):
    """会话 → ContactRemarkConfig scope：群聊=group，单聊=user。"""
    return SCOPE_GROUP if conv.chat_type == Conversation.CHAT_GROUP else SCOPE_USER


def _conv_json(c, remarks=None, contact_ids=None, skip_contact_fallback=False, _timing=None, pinyin_cache=None):
    """会话出参（脱敏契约）：不含 wxid；名称未解析 → name=None + alias，头像一并匿名。

    展示优先级：ContactRemarkConfig.remark_name > 中间方昵称 > 匿名标识。
    附 pinyin/initials/pinyin_toks 供会话搜索框拼音匹配（输入 zhang/z 命中 张峰）。

    contact_ids 可选批量 dict（列表接口传）；skip_contact_fallback=True 时
    批量 miss 直接返回 None，不再单条白查——列表接口里 200+ 次 miss 累计 1.3s 就是被这拖慢的。
    单点接口（open_conversation / list_messages）不传 skip，miss 会单查兜底。

    pinyin_cache 可选 dict（key=name → (py_all, py_toks, py_init)），列表接口预计算传进来，
    避免每行独立调三次 pypinyin。单点接口不传则现场计算。

    _timing 可选：外部传空 dict，内部填充各子步骤耗时（contact_query_ms / pinyin_ms /
    resolve_name_ms / hmac_ms / build_dict_ms）。
    """
    remarks = remarks or {}
    contact_ids = contact_ids or {}
    _t_res0 = time.perf_counter()
    scope = _scope_of(c)
    remark_name = (remarks.get((scope, c.wxid)) or "").strip()
    if remark_name:
        name = remark_name
    else:
        name = anonymize.resolved_name(c.name, c.wxid)
    _t_res1 = time.perf_counter()

    # conv → contact_id：先查批量 dict，miss 按需单条回退
    contact_type = Contact.TYPE_FRIEND if c.chat_type == Conversation.CHAT_SINGLE else Conversation.CHAT_GROUP
    key = (c.openid, c.wxid, contact_type)
    contact_id = contact_ids.get(key)
    _cq0 = time.perf_counter()
    if contact_id is None and not skip_contact_fallback:
        contact = Contact.query.filter_by(
            wxid=c.wxid, openid=c.openid, type=contact_type, deleted_at=None,
        ).first()
        if contact:
            contact_id = contact.id
    _cq1 = time.perf_counter()

    # pinyin：优先从预计算缓存取；没有就现场算（单点接口正常走这条）
    _py0 = time.perf_counter()
    cached = (pinyin_cache or {}).get(name)
    if cached:
        py_all, py_toks, py_init = cached
    else:
        py_all = full_pinyin(name)
        py_toks = pinyin_tokens(name)
        py_init = pinyin_initials(name)
    _py1 = time.perf_counter()

    # HMAC 脱敏：alias_of / avatar_or_none（都带 lru_cache，但 miss 时还是有开销）
    _hm0 = time.perf_counter()
    alias = anonymize.alias_of(c.wxid)
    avatar = anonymize.avatar_or_none(name, c.avatar)
    _hm1 = time.perf_counter()

    _bd0 = time.perf_counter()
    result = {
        "id": c.id,
        "chat_type": c.chat_type,
        "contact_id": contact_id,
        "name": name,
        "avatar": avatar,
        "alias": alias,
        "pinyin": py_all,
        "pinyin_toks": py_toks,
        "initials": py_init,
        "unread_count": c.unread_count,
        "pinned": c.pinned,
        "muted": c.muted,
        "last_msg": c.last_msg,
        "last_msg_at": c.last_msg_at.strftime("%Y-%m-%d %H:%M:%S") if c.last_msg_at else None,
        "last_read_at": c.last_read_at.strftime("%Y-%m-%d %H:%M:%S") if c.last_read_at else None,
    }
    _bd1 = time.perf_counter()

    if _timing is not None:
        _timing["resolve_name_ms"] = (_t_res1 - _t_res0) * 1000
        _timing["contact_query_ms"] = (_cq1 - _cq0) * 1000
        _timing["pinyin_ms"] = (_py1 - _py0) * 1000
        _timing["hmac_ms"] = (_hm1 - _hm0) * 1000
        _timing["build_dict_ms"] = (_bd1 - _bd0) * 1000

    return result


def _msg_json(m, sender_map=None, _timing=None, media_map=None):
    """消息出参（脱敏契约）：不含 sender_wxid；发言人展示字段走
    group_member.sender_view 唯一拼装点（与 WS 广播同口径，防两处漂移）。

    media_map 可选（批量模式）：预先用 with_media_ids 查好的 dict。
    传了就用 apply_media_map（零 DB 开销），不传就单条 with_media_id（N+1）。

    _timing 可选：外部传空 dict，内部填充 sv_ms / wm_ms（当前这一条的分段耗时）。
    """
    info = (sender_map or {}).get(m.sender_wxid or "") or {}
    _sv0 = time.perf_counter()
    sender_parts = group_member.sender_view(m.sender_wxid, info, m.sender_name)
    sv_ms = (time.perf_counter() - _sv0) * 1000

    _wm0 = time.perf_counter()
    if media_map is not None:
        payload = apply_media_map(m.payload, m.content, media_map)
    else:
        payload = with_media_id(m.payload, m.content)
    wm_ms = (time.perf_counter() - _wm0) * 1000

    if _timing is not None:
        _timing["sv_ms"] = sv_ms
        _timing["wm_ms"] = wm_ms

    return {
        "id": m.id,
        "msg_type": m.msg_type,
        "direction": m.direction,
        **sender_parts,
        "content": m.content,
        "payload": payload,
        "operator_name": m.operator_name or "",
        "create_time": m.create_time.strftime("%Y-%m-%d %H:%M:%S"),
        "status": m.status,
    }


# ---------- 消息历史搜索 ----------

@bp.get("/api/messages/search")
@require_role()
def search_messages():
    """历史消息搜索：关键词 + 日期范围 + 类型 + 发送人筛选，跨会话返回。

    Query params:
        q           关键词（模糊匹配 content）
        conv_id     可选，限定某个会话内搜索
        msg_type    可选，限定消息类型（1文本 2图片 3文件 4视频 5链接 6语音 7表情 9合并转发）
        direction   可选，1入方向(客户) 2出方向(客服)
        sender      可选，发送人名称模糊匹配
        date_from   可选，起始日期 YYYY-MM-DD
        date_to     可选，结束日期 YYYY-MM-DD
        page_size   可选，默认 50，最大 200
        before_id   可选，翻页游标

    返回 { items: [...], total, next_before_id }
    """
    from datetime import datetime as _dt

    openids = _my_openids()
    if not openids:
        return jsonify(code=0, msg="success", data={"items": [], "total": 0, "next_before_id": None})

    q = (request.args.get("q") or "").strip()
    conv_id = request.args.get("conv_id", type=int)
    msg_type = request.args.get("msg_type", type=int)
    direction = request.args.get("direction", type=int)
    sender = (request.args.get("sender") or "").strip()
    date_from = request.args.get("date_from")
    date_to = request.args.get("date_to")
    page_size = request.args.get("page_size", 50, type=int)
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    before_id = request.args.get("before_id", type=int)

    # 基础查询：归属校验 + 软删除过滤
    mq = (
        db.session.query(Message, Conversation)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .filter(
            Conversation.deleted_at.is_(None),
            Conversation.openid.in_(openids),
            Message.deleted_at.is_(None),
        )
    )

    # 各维度筛选
    if conv_id:
        mq = mq.filter(Conversation.id == conv_id)
    if q:
        mq = mq.filter(Message.content.ilike(f"%{q}%"))
    if msg_type:
        mq = mq.filter(Message.msg_type == msg_type)
    if direction:
        mq = mq.filter(Message.direction == direction)
    if sender:
        mq = mq.filter(
            db.or_(
                Message.sender_name.ilike(f"%{sender}%"),
                Message.operator_name.ilike(f"%{sender}%"),
            )
        )
    if date_from:
        try:
            dt = _dt.strptime(date_from, "%Y-%m-%d")
            mq = mq.filter(Message.create_time >= dt)
        except ValueError:
            pass
    if date_to:
        try:
            dt = _dt.strptime(date_to, "%Y-%m-%d")
            # 包含当天全天
            mq = mq.filter(Message.create_time < dt.replace(hour=23, minute=59, second=59))
        except ValueError:
            pass

    # 翻页锚点
    if before_id:
        anchor = db.session.query(Message.create_time, Message.id).filter(
            Message.id == before_id, Message.deleted_at.is_(None)
        ).first()
        if anchor is not None:
            anchor_time, anchor_id = anchor
            mq = mq.filter(
                (Message.create_time < anchor_time)
                | ((Message.create_time == anchor_time) & (Message.id < anchor_id))
            )

    # 先取总数（不带翻页条件）
    total = mq.count()

    # 排序 + 限制
    pairs = (
        mq.order_by(Message.create_time.desc(), Message.id.desc())
        .limit(page_size)
        .all()
    )

    items = []
    for msg, conv in pairs:
        sender_map = group_member.sender_map_for(conv, [msg.sender_wxid] if conv.chat_type == Conversation.CHAT_GROUP else [])
        msg_json = _msg_json(msg, sender_map)
        msg_json["conversation"] = _conv_json(conv)
        items.append(msg_json)

    has_more = len(items) == page_size
    next_before_id = pairs[-1][0].id if has_more and pairs else None

    return jsonify(code=0, msg="success", data={
        "items": items,
        "total": total,
        "next_before_id": next_before_id,
    })


# ---------- 消息日期元数据（给前端日历用） ----------

@bp.get("/api/messages/date-meta")
@require_role()
def messages_date_meta():
    """返回有消息的日期集合，供日历组件渲染。

    Query params:
        conv_id  可选，限定某个会话；不传=跨全部会话

    返回 { years, monthsByYear, dates }
      years:         [2025, 2026]                     升序
      monthsByYear:  { "2026": [10, 11], "2025": [12] }
      dates:         ["2026-11-01", "2026-11-15", ...]
    """
    from sqlalchemy import distinct, func

    openids = _my_openids()
    conv_id = request.args.get("conv_id", type=int)

    q = (
        db.session.query(Message)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .filter(
            Conversation.deleted_at.is_(None),
            Conversation.openid.in_(openids),
        )
    )
    if conv_id:
        q = q.filter(Conversation.id == conv_id)

    # distinct 日期
    date_rows = (
        q.with_entities(distinct(func.date(Message.create_time)))
        .order_by(func.date(Message.create_time).asc())
        .all()
    )

    dates = sorted(str(r[0]) for r in date_rows)

    years_set = set()
    months_map = {}
    for d in dates:
        y, m, _ = d.split("-")
        yi = int(y)
        mi = int(m)
        years_set.add(yi)
        months_map.setdefault(y, set()).add(mi)

    years = sorted(years_set)
    months_by_year = {y: sorted(ms) for y, ms in months_map.items()}

    return jsonify(code=0, msg="success", data={
        "years": years,
        "monthsByYear": months_by_year,
        "dates": dates,
    })
