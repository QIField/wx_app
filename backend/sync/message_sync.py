"""收消息轮询：定时向中间方增量拉新消息并入库（多设备版）。

每轮遍历所有已绑定微信设备的启用账号，逐设备执行：
读该设备游标 → 调 get_message 拉增量 → 去重 → 入库 + 更新会话 → 推游标。
游标按 openid 隔离（sync_cursor.uk_openid_type），互不干扰。

联调实测（2026-10-29）已确认的真实结构：
- data.list 数组，元素含 from_wxid/to_wxid/msg_type(字符串)/content/create_time(RFC 1123)/raw_json
- 群消息 content = "发言人wxid:\n正文"，需拆分
- new_msg_id 在 raw_json 的 NewMsgId 字段里
- 无 is_sender：from==设备wxid 视为自己发出（设备wxid 由接收消息的 to_wxid 学习，见 _device_wxid）
"""
from datetime import datetime, timedelta

from backend.adapter import client as middle_client
from backend.extensions import db
from backend.models.conversation import Conversation
from backend.models.device import Device
from backend.models.message import Message
from backend.models.sync_cursor import SyncCursor
from backend.services import conversations as conversation_service
from backend.services.audit import AuditLog, AuditModule, log_action
from backend.services.devices import pollable_devices
from backend.sync import msg_xml, revoke, sysmsg
from backend.sync.media_predownload import enqueue_predownload

PAGE_SIZE = 100        # 每轮拉一页；单轮增量超一页的情况极少，靠下一轮补
FIRST_HOURS = 1        # 首次运行没有游标时，从最近 1 小时开始拉

# 设备自己的 wxid：中间方 raw_json 不提供，靠历史接收消息的 to_wxid 学习后缓存（进程内）
_SELF_WXID_CACHE: dict[str, str] = {}

# 中间方消息类型编码 → 本系统类型（微信常见编码，联调时校准）
_TYPE_MAP = {
    1: Message.MSG_TEXT,
    3: Message.MSG_IMAGE,
    34: Message.MSG_VOICE,
    43: Message.MSG_VIDEO,
    47: Message.MSG_EMOJI,
    49: Message.MSG_LINK,  # appmsg：链接/文件类，暂归链接
}

# content XML 内容分类 → 本系统类型（msg_type=1 里塞的图片/链接/撤回等，实测 2026-10-31）
_KIND_TO_TYPE = {
    msg_xml.IMAGE: Message.MSG_IMAGE,
    msg_xml.VIDEO: Message.MSG_VIDEO,
    msg_xml.VOICE: Message.MSG_VOICE,
    msg_xml.EMOJI: Message.MSG_EMOJI,
    msg_xml.FILE: Message.MSG_FILE,
    msg_xml.LINK: Message.MSG_LINK,
    msg_xml.QUOTE: Message.MSG_QUOTE,
}


def sync_once(app):
    """跑一轮同步：遍历所有绑定设备的账号，逐设备拉增量。由定时器或测试触发。

    已判定离线的设备整轮跳过（不发 get_message），等在线检测翻身自动恢复。
    """
    with app.app_context():
        for openid in pollable_devices():
            try:
                pushed, revokes = sync_device(openid)
            except Exception as exc:  # noqa: BLE001 单设备失败不拖垮其他设备
                db.session.rollback()
                log_action(AuditModule.SYNC, "消息同步", f"设备 {openid}",
                           result=AuditLog.RESULT_FAIL, detail=str(exc)[:255])
                continue
            # 先推撤回、再推新消息：避免同轮内撤回事件把新消息的会话摘要覆盖回撤回文案
            # （后端数据库 last_msg 已按真实时间排好，但前端 WS 到达顺序决定最终显示）
            broadcast_revokes(revokes, openid)
            broadcast_messages(pushed, openid)
            if pushed:  # 新消息涉及的会话缺名称/头像时立即补拉（函数内部自行容错）
                from backend.sync.profile_sync import refresh_missing_profiles

                refresh_missing_profiles(openid, [p["conversation_id"] for p in pushed])
            enqueue_predownload(pushed)  # 只入队，媒体由后台线程下载，不阻塞下一轮收消息


def sync_device(openid):
    """同步单台设备，返回 (待广播的新消息列表, 撤回事件列表)，commit 已完成。

    翻页拉取直到遇到"空页"或"本页全部重复"为止。
    中间方返回是「全网最新 100 条一页」，不是按 start_create_time 增量切，
    所以小群消息会被大群挤到后面页，必须翻。
    """
    cursor = _get_cursor(openid)
    since_str = cursor.last_sync_time.strftime("%Y-%m-%d %H:%M:%S")
    latest = cursor.last_sync_time
    pushed = []
    revokes = []
    group_event_groups = set()
    MAX_PAGES = 20  # 单设备单轮最多翻 2000 条，防中间方异常无限循环

    for page in range(1, MAX_PAGES + 1):
        params = {
            "start_create_time": since_str,
            "page": page,
            "page_size": PAGE_SIZE,
        }
        try:
            body = middle_client.call("messag_api", "get_message", params, uuid=False, openid=openid)
        except Exception:
            db.session.rollback()  # 拉取失败：游标不动，下一轮重来
            return [], []

        items = _extract_messages(body)
        if not items:
            break

        page_oldest_time = min(
            t for t in (_parse_time(it.get("create_time")) for it in items) if t is not None
        ) if items else None
        page_new_count = 0
        for item in items:
            fields = _normalize(item, openid)
            if fields is None:
                continue
            if fields.get("group_event"):
                group_event_groups.add(fields["peer_wxid"])
            saved = _save_message(openid, item, revokes, _fields=fields)
            if saved is None:
                continue  # 重复消息/noise 等内部兜底跳过
            pushed.append(saved)
            page_new_count += 1
            if saved["create_time"] > latest:
                latest = saved["create_time"]

        # 停止条件（任一命中即停）：
        # 1) 本页返回条数 < page_size → 中间方已经到底，后面没了
        # 2) 本页最老消息 <= 游标 → 全是已同步的旧消息
        # 3) page > 1 且本页 0 条新入库 → 全重复，增量收完
        if len(items) < PAGE_SIZE \
                or (page_oldest_time is not None and page_oldest_time <= cursor.last_sync_time) \
                or (page > 1 and page_new_count == 0):
            break

    cursor.last_sync_time = latest
    db.session.commit()

    # 群事件（进群/退群/被踢）→ 立即 chatroom_info 补拉，让成员名册对齐
    if group_event_groups:
        _refresh_group_events(openid, group_event_groups)

    return pushed, revokes


def _refresh_group_events(openid, group_wxids):
    """群事件触发的 chatroom_info 补拉：让成员名册与微信权威名册对齐。

    成员退群后，save_members → reconcile 会把不在 memberList 里的成员
    标记 deleted_at。这条链路是退群清理的主路径——兜底轮只处理"缺资料"
    的群，已齐资料的群靠这里的事件驱动同步。
    """
    from backend.models.conversation import Conversation
    from backend.sync import group_profile

    try:
        convs = Conversation.query.filter(
            Conversation.openid == openid,
            Conversation.wxid.in_(group_wxids),
            Conversation.chat_type == Conversation.CHAT_GROUP,
            Conversation.deleted_at.is_(None),
        ).all()
        if convs:
            group_profile.refresh_groups_now(openid, convs)
    except Exception as exc:  # noqa: BLE001 补拉失败不影响收消息主链路
        db.session.rollback()
        from flask import current_app

        current_app.logger.warning("群事件名册补拉失败: %s", exc)


def broadcast_messages(pushed, openid=""):
    """commit 之后才广播：保证前端听到推送时库里一定能查到。

    群消息发言人昵称/头像实时关联群成员名册（存库是 wxid 原文），
    前端直接消费推送数据，所以这里解析完再推；无昵称时按脱敏契约
    回退「匿名 + 编码」，绝不把 wxid 原文推给前端。
    openid 随事件下发：多账号前端靠它路由到对应账号卡片（跨账号 toast）。
    """
    if not pushed:
        return
    from backend.models.conversation import Conversation
    from backend.services.quote_media import with_media_id
    from backend.sync import group_member
    from backend.ws import hub

    sender_maps = {}
    conv_ids = {p["conversation_id"] for p in pushed}
    convs = Conversation.query.filter(Conversation.id.in_(conv_ids)).all()
    for conv in convs:
        wxids = [p["sender_wxid"] for p in pushed if p["conversation_id"] == conv.id]
        sender_maps[conv.id] = group_member.sender_map_for(conv, wxids)

    for saved in pushed:
        if saved["direction"] == Message.DIR_IN:
            # ----- 互斥协议拦截（插件） -----
            # 同一群多设备同时在线时，只有 Leader 执行自动报价，其余静默丢弃
            # 插件内部异常会兜底放行，绝不阻断收信链路
            from backend.plugins.mutex_protocol import should_process as _mutex_should
            if _mutex_should(saved["conversation_id"], openid=openid):
                # 自动报价触发器（阶段 2）：内部自带资格判定与异常兜底，不影响收信
                # 传消息原始 create_time，用于 AI 开关时间闸门过滤历史消息
                from backend.services.auto_quote import on_new_message

                on_new_message(saved["conversation_id"], message_time=saved["create_time"])
        info = sender_maps.get(saved["conversation_id"], {}).get(saved["sender_wxid"] or "")
        hub.broadcast("new_message", {
            "message_id": saved["message_id"],
            "conversation_id": saved["conversation_id"],
            "openid": openid,
            "direction": saved["direction"],
            "msg_type": saved["msg_type"],
            "content": saved["content"],
            "payload": with_media_id(saved.get("payload") or {}, saved.get("content")),  # 引用图片带 media_id
            "summary": saved.get("summary") or "",  # 会话列表摘要：后端算好的，前端直接用
            **group_member.sender_view(saved["sender_wxid"], info, saved["sender_name"]),
            "create_time": saved["create_time"].strftime("%Y-%m-%d %H:%M:%S"),
        })


def broadcast_revokes(revokes, openid=""):
    """撤回事件广播：前端把对应气泡换成微信样式灰条；openid 供多账号路由。"""
    from backend.ws import hub
    for event in revokes:
        hub.broadcast("message_revoked", {**event, "openid": openid})


def _get_cursor(openid):
    """拿该设备的收消息游标，没有就建一行（从最近 1 小时开始）。"""
    row = (
        SyncCursor.query.filter_by(openid=openid, cursor_type=SyncCursor.CURSOR_MSG)
        .filter(SyncCursor.deleted_at.is_(None))
        .first()
    )
    if row is None:
        row = SyncCursor(
            openid=openid,
            cursor_type=SyncCursor.CURSOR_MSG,
            last_sync_time=datetime.now() - timedelta(hours=FIRST_HOURS),
        )
        db.session.add(row)
        db.session.flush()
    return row


def _extract_messages(body):
    """从 get_message 返回里取消息列表（结构以实际返回为准，联调校准）。"""
    data = body.get("data")
    if isinstance(data, list):
        return data
    return (data or {}).get("list") or []


def _save_message(openid, item, revokes=None, _fields=None):
    """单条消息入库：去重 → 转字段 → 建/找会话 → 写 message → 更新会话。

    撤回通知不入库：按 msgid 定位原消息打 revoked 标记，事件挂到 revokes；
    原消息找不到（未同步过）就落一条系统灰条兜底，保证撤回这件事可见。
    噪音消息（51 状态同步/游戏中心等微信不渲染的事件）入库即软删：留底
    不展示，不建会话、不广播、不刷摘要。正常入库时返回推送信息字典
    （commit 后供广播用）；重复或坏数据返回 None。

    _fields：外部已算好的 normalize 结果（sync_device 提前算一次用来
    判断群事件，避免这里重复解析）；None 时内部自己调 _normalize。
    """
    fields = _fields if _fields is not None else _normalize(item, openid)
    if fields is None:
        return None

    # 撤回通知：标记原消息或落兜底灰条，本身不作为消息入库
    if fields["revoke"]:
        return revoke.apply_revoke(openid, fields, revokes)

    # 去重：middle_msg_id 已存在就整条跳过（含已软删的，重推不复活）
    if fields["middle_msg_id"]:
        exists = Message.query.filter_by(
            middle_msg_id=fields["middle_msg_id"]
        ).first()
        if exists is not None:
            return None

    if fields["noise"]:
        # 噪音：会话不存在就不建不存（杜绝"自己跟自己"的同步垃圾会话）
        conv = conversation_service.get_or_create(
            openid, fields["peer_wxid"], fields["chat_type"], create=False
        )
        if conv is None:
            return None
        db.session.add(_build_message(fields, conv, deleted=True))
        return None  # 不广播、不刷会话摘要

    conv = conversation_service.get_or_create(openid, fields["peer_wxid"], fields["chat_type"])

    msg = _build_message(fields, conv)
    db.session.add(msg)
    # 立即 flush 拿到自增 id：不 flush 时 msg.id 为 None，广播出去的 message_id
    # 就是 null，前端无法按 id 幂等去重，同一条消息会被重复追加成多个气泡
    db.session.flush()

    # 维护会话：最后一条消息冗余；只有收到的才计未读
    if fields["direction"] == Message.DIR_IN:
        conv.unread_count = (conv.unread_count or 0) + 1
    # 不倒退更新：中间方返回顺序不保证严格按时间，旧消息不能覆盖新摘要
    if fields["create_time"] >= (conv.last_msg_at or fields["create_time"]):
        conv.last_msg = conversation_service.short_summary(
            fields["msg_type"], fields["content"]
        )
        conv.last_msg_at = fields["create_time"]

    return {
        "message_id": msg.id,
        "conversation_id": conv.id,
        "direction": fields["direction"],
        "msg_type": fields["msg_type"],
        "content": fields["content"],
        "payload": fields["payload"],
        "summary": conv.last_msg,  # 后端算好的会话摘要，前端直接用（勿重复造轮子）
        "sender_wxid": fields["sender_wxid"],
        "sender_name": fields["sender_name"],
        "create_time": fields["create_time"],
    }


def _build_message(fields, conv, deleted=False):
    """fields → Message 行；noise 走软删留底（deleted_at=now）。"""
    return Message(
        conversation_id=conv.id,
        msg_type=fields["msg_type"],
        direction=fields["direction"],
        sender_wxid=fields["sender_wxid"],
        sender_name=fields["sender_name"],
        content=fields["content"],
        payload=fields["payload"],
        middle_msg_id=fields["middle_msg_id"],
        new_msg_id=fields["new_msg_id"],
        create_time=fields["create_time"],
        status=Message.ST_SENT,  # 同步进来的消息（含手机自己发的）都已完成，不能显示"发送中"
        deleted_at=datetime.now() if deleted else None,
    )


def _normalize(item, openid=""):
    """中间方一条消息 → 入库字段（结构按 2026-10-29 联调实测）。

    方向规则见 _direction_and_sender；content 实为微信 XML 时（实测
    图片/链接/撤回都塞在 msg_type=1 里）按内容还原真实类型，撤回通知
    带出定位信息交 revoke.apply_revoke 处理，系统事件交 sysmsg.resolve。
    """
    try:
        raw = _parse_raw_json(item.get("raw_json"))
        peer_wxid, content, sender_wxid, direction = _direction_and_sender(item, raw, openid)
        if not peer_wxid:
            return None

        # msg_type 实测是字符串 "1"，转 int 再查映射
        try:
            raw_type = int(item.get("msg_type"))
        except (TypeError, ValueError):
            raw_type = 1
        msg_type = _TYPE_MAP.get(raw_type, Message.MSG_TEXT)

        create_time = _parse_time(item.get("create_time"))
        if create_time is None:
            return None

        # 按内容还原真实类型（撤回通知单独标记，卡片类补结构化信息给前端）
        revoke = None
        sys_notice = False
        noise = False
        group_event = False  # 群成员/设置变更事件（sysmsgtemplate）→ 触发 chatroom_info 补拉
        kind = msg_xml.classify(content)
        if kind == msg_xml.REVOKE:
            revoke = msg_xml.revoke_info(content)
        elif kind is not None:
            msg_type = _KIND_TO_TYPE[kind]
        elif raw_type == sysmsg.STATUS_NOTIFY or content.lstrip().startswith("<"):
            # 撤回之外的系统事件：能转文案的转微信同款灰条，
            # 微信不渲染的（51/游戏中心等）标噪音软删
            # 在 content 被灰条文案替换前先判断是否群事件
            if "@chatroom" in peer_wxid and msg_xml.is_group_event(content):
                group_event = True
            sys_gray, noise = sysmsg.resolve(content, raw_type, openid)
            if sys_gray:
                content = sys_gray
                sys_notice = True
        payload = dict(item)
        if sys_notice:
            payload["system"] = True
        if noise:
            payload["noise"] = True
        if group_event:
            payload["group_event"] = True
        if kind in (msg_xml.LINK, msg_xml.FILE):
            payload["app"] = msg_xml.app_info(content)
        if kind == msg_xml.QUOTE:
            payload["quote"] = msg_xml.quote_info(content)
        if kind == msg_xml.IMAGE:
            # 缩略图宽高随消息下发：前端加载前精确占位，图片不再顶跳聊天窗
            size = msg_xml.image_size(content)
            if size:
                payload["w"], payload["h"] = size

        return {
            "direction": (
                Message.DIR_OUT if sys_notice else direction
            ),  # 系统灰条方向无意义，置出方向避免占未读数
            "peer_wxid": peer_wxid,
            "chat_type": (
                Conversation.CHAT_GROUP
                if "@chatroom" in peer_wxid
                else Conversation.CHAT_SINGLE
            ),
            "sender_wxid": sender_wxid,
            "sender_name": (
                "系统" if sys_notice
                else (item.get("sender_name") or _device_label(openid, direction, sender_wxid))
            ),
            "msg_type": msg_type,
            "content": content,
            "payload": payload,
            "revoke": revoke,
            "noise": noise,
            "group_event": group_event,  # 群成员/设置变更 → 触发 chatroom_info 补拉
            "middle_msg_id": str(item.get("msg_id") or ""),
            "new_msg_id": str(
                item.get("new_msg_id")
                or raw.get("NewMsgId")
                or (raw.get("Data") or {}).get("NewMsgId")
                or ""
            ),
            "create_time": create_time,
        }
    except Exception:
        return None  # 单条坏数据不拖垮整轮


def _direction_and_sender(item, raw, openid=""):
    """方向与发言人：from == 设备自己的 wxid 视为「自己发出」。

    中间方 raw_json 只有 Data.FromUserName/ToUserName，没有 Wxid、也没有 is_sender，
    所以设备 wxid 靠 _device_wxid 从历史接收消息的 to_wxid 学习；学到之前退回
    to_wxid 兜底（老逻辑）。群消息 content = "发言人wxid:\\n正文"，拆出发言人。
    """
    from_wxid = item.get("from_wxid", "")
    to_wxid = item.get("to_wxid", "")
    content = item.get("content") or ""
    self_wxid = raw.get("Wxid") or _device_wxid(openid)
    is_self = (
        bool(item.get("is_sender"))
        or (bool(self_wxid) and from_wxid == self_wxid)
        or from_wxid == to_wxid
    )

    peer_wxid = to_wxid if is_self else from_wxid
    sender_wxid = from_wxid

    # 群消息从 content 提取真正的发言人 wxid（中间方 from_wxid 给的是群 wxid，
    # 不是发言人）—— 必须先做这步，后面"同 org 同事判定"才能拿到正确的 wxid
    if not is_self and "@chatroom" in peer_wxid and ":\n" in content:
        head, _, rest = content.partition(":\n")
        if head and "\n" not in head:
            sender_wxid = head
            content = rest

    # 扩展：同 org 下同事发的也视为"自己人"（OUT 方向），避免被当客户消息
    # 关键：判定用 sender_wxid（已提取好发言人），不能用 from_wxid（群消息里是群 wxid）
    if not is_self and openid and sender_wxid:
        try:
            from backend.services.devices import get_org_staff_wxids

            staff_set = get_org_staff_wxids(openid)
            if sender_wxid in staff_set:
                is_self = True
                # 仅覆盖方向：自己人发言 → OUT，避免被 quote analyzer 当客户询价。
                # peer_wxid 保持前面算好的值（由协议 from/to 决定会话归属），
                # 不能跟着翻 to_wxid —— 群消息跨设备同步时会被塞进自己的私聊。
        except Exception:
            pass  # 异常兜底：宁可方向误判（入口有互斥协议再拦）

    direction = Message.DIR_OUT if is_self else Message.DIR_IN
    return peer_wxid, content, sender_wxid, direction


def _device_label(openid, direction, sender_wxid):
    """落库署名兜底：自己发出的消息优先设备名称（记录层跨设备可区分），无名称退 wxid。"""
    if direction == Message.DIR_OUT and openid:
        dev = Device.query.filter(
            Device.openid == openid, Device.deleted_at.is_(None),
        ).first()
        if dev and dev.name:
            return dev.name
    return sender_wxid


def _device_wxid(openid):
    """学习设备自己的 wxid：收到的消息 to_wxid 恒为自己，取最近 200 条出现最多的。

    没有这个值就分不清「业务端/手机自己发的」和「客户发来的」：手机发的消息会被
    当成客户消息显示在左侧。进程内缓存 + Device.wxid 持久化双保险。

    读取优先级：Device.wxid 持久化列 → 进程内缓存 → 历史消息学习（学习后回写）。
    """
    if not openid:
        return ""

    # 快速路径：Device.wxid 持久化列已有值 → 直接用
    try:
        from backend.models.device import Device

        dev = Device.query.filter(Device.openid == openid, Device.deleted_at.is_(None)).first()
        if dev is not None and dev.wxid:
            _SELF_WXID_CACHE[openid] = dev.wxid  # 顺便回填进程内缓存
            return dev.wxid
    except Exception:  # noqa: BLE001 Device 表还没 wxid 列（新部署）或其他异常
        pass

    # 进程内缓存
    if openid in _SELF_WXID_CACHE:
        return _SELF_WXID_CACHE[openid]

    # 从历史消息学习
    self_wxid = ""
    try:
        from collections import Counter

        rows = (
            db.session.query(Message.payload)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .filter(
                Conversation.openid == openid,
                Message.direction == Message.DIR_IN,
                Message.deleted_at.is_(None),
            )
            .order_by(Message.id.desc())
            .limit(200)
            .all()
        )
        counts = Counter(
            p.get("to_wxid")
            for (p,) in rows
            if isinstance(p, dict) and (p.get("to_wxid") or "").startswith("wxid_")
        )
        if counts:
            self_wxid = counts.most_common(1)[0][0]
    except Exception:
        self_wxid = ""

    # 学到后回写 Device.wxid（持久化，下次进程重启也能直接读）
    if self_wxid:
        _SELF_WXID_CACHE[openid] = self_wxid
        try:
            from backend.models.device import Device

            dev = Device.query.filter(Device.openid == openid, Device.deleted_at.is_(None)).first()
            if dev is not None and not dev.wxid:
                dev.wxid = self_wxid
                db.session.commit()
        except Exception:  # noqa: BLE001 回写失败不影响主流程
            db.session.rollback()

    return self_wxid


def _parse_raw_json(value):
    """解析 raw_json 字符串（里面藏着设备wxid和NewMsgId），失败返回空 dict。"""
    if not value:
        return {}
    import json

    try:
        obj = json.loads(value)
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        return {}


def _parse_time(value):
    """兼容三种实测/文档格式：
    - RFC 1123 "Thu, 29 Oct 2026 18:16:04 GMT"（实测：字面值即北京时间，不做时区换算）
    - "YYYY-MM-DD HH:MM:SS"
    - 秒级时间戳
    """
    from email.utils import parsedate_to_datetime

    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value)
    text = str(value)
    if text.endswith("GMT"):
        try:
            dt = parsedate_to_datetime(text)
            # 中间方的 GMT 标注不可信，按字面值取本地时间
            return datetime(
                dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second
            )
        except (ValueError, TypeError):
            return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None
