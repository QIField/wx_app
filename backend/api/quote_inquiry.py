"""询价查询 + 人工动作 API（阶段 3 查询 / 阶段 6 动作）：前端右栏报价处理台的数据源与操作口。

数据由阶段 2 守门分流落表（services/quote_dispatch），状态机见 models/quote_inquiry.py。
price_json 为阶段 4 回写的报价卡（契约 A r 结构 + pricing 块），sent_at 阶段 5 回写。

- GET  /api/quote/inquiries：列表（状态/会话过滤、分页）。
- POST /api/quote/inquiries/{id}/send：人工发送报价（可选 body.price 改价 → 话术联动
  重建 → 图前文后发出，置已报价）；下发失败转 review 返 502。
- POST /api/quote/inquiries/{id}/ignore：人工忽略（置 ignored）。

权限口径与工作台一致：只能看/操作自己绑定设备会话的询价（Conversation.openid ∈ 绑定设备）。
"""
from flask import Blueprint, g, jsonify, request
import time
from bisect import bisect_left
from collections import defaultdict
from datetime import timedelta as _td

from backend import qq_client
from backend.config import SEND_ENABLED
from backend.extensions import db
from backend.models.conversation import Conversation
from backend.models.quote_inquiry import QuoteInquiry
from backend.services import anonymize, quote_sender
from backend.services.auth import require_role
from backend.services.devices import user_openids
from backend.services.quote_dispatch import notify_inquiry
from backend.services.quote_pricing import rebuild_quote_text, rebuild_quote_text_with_override, _quote_text
from sqlalchemy import func as _f

bp = Blueprint("quote_inquiry", __name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


@bp.get("/api/quote/inquiries")
@require_role()
def list_inquiries():
    """询价列表：?status=0-4 过滤状态，?conversation_id= 定位会话，
    ?openid= 精确限定设备（多设备场景下前端传 chat.activeOpenid），id 倒序分页。
    openid 未传时 fallback 账号绑定的所有设备（向后兼容）。"""
    _t0 = time.perf_counter()
    all_openids = user_openids(g.current_user.id)
    if not all_openids:
        return jsonify(code=0, msg="success", data={"total": 0, "page": 1, "limit": 0, "list": []})

    exact_openid = (request.args.get("openid") or "").strip()
    if exact_openid:
        if exact_openid not in all_openids:
            return jsonify(code=403, msg="无权访问该设备的询价"), 403
        openids = [exact_openid]
    else:
        openids = all_openids

    query = (
        db.session.query(QuoteInquiry, Conversation)
        .join(Conversation, QuoteInquiry.conversation_id == Conversation.id)
        .filter(
            QuoteInquiry.deleted_at.is_(None),
            Conversation.deleted_at.is_(None),
            Conversation.openid.in_(openids),
        )
    )

    raw_status = (request.args.get("status") or "").strip()
    if raw_status:
        try:
            status = int(raw_status)
        except ValueError:
            return jsonify(code=400, msg="status 必须是 0-4 的数字"), 400
        if status not in QuoteInquiry.STATUS_LABELS:
            return jsonify(code=400, msg=f"status 只能是 {sorted(QuoteInquiry.STATUS_LABELS)}"), 400
        query = query.filter(QuoteInquiry.status == status)

    conv_id = request.args.get("conversation_id", type=int)
    if conv_id:
        query = query.filter(QuoteInquiry.conversation_id == conv_id)

    page = max(1, request.args.get("page", 1, type=int))
    limit = max(1, min(request.args.get("limit", DEFAULT_LIMIT, type=int), MAX_LIMIT))

    _tq0 = time.perf_counter()
    # total 仅列表翻页场景有用，工作台 feed 根本不读；去掉 count() 省一次全表扫描
    total = None
    rows = (
        query.order_by(QuoteInquiry.id.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    _tq1 = time.perf_counter()

    # daily_seq 批量预计算：按日期分组（通常 5~10 天），每天查一次全量 id 列表，bisect 定位序号。
    # 兼容 MySQL 5.7（无窗口函数），且只查 id 列走索引覆盖，比 200 条独立 COUNT SQL 快一个量级。
    _ds0 = time.perf_counter()
    daily_seq_map = {}  # row.id -> daily_seq
    if rows:
        # 按日分组
        day_groups = defaultdict(list)  # (day_start, day_end) -> [row, ...]
        for row, conv in rows:
            if row.created_at:
                ds = row.created_at.replace(hour=0, minute=0, second=0, microsecond=0)
                de = ds + _td(days=1)
                day_groups[(ds, de)].append(row)

        # 每组：查全量 id（升序），bisect 定位每个返回行的序号
        for (day_start, day_end), day_rows in day_groups.items():
            all_day_ids = db.session.query(QuoteInquiry.id).filter(
                QuoteInquiry.deleted_at.is_(None),
                QuoteInquiry.created_at >= day_start,
                QuoteInquiry.created_at < day_end,
            ).order_by(QuoteInquiry.id.asc()).all()
            all_day_ids = [r[0] for r in all_day_ids]  # list[int]
            for r in day_rows:
                # bisect_left 返回 r.id 在全量列表中的插入位置 = 序号（从 0 起）
                idx = bisect_left(all_day_ids, r.id)
                daily_seq_map[r.id] = idx + 1  # daily_seq 从 1 起
    _ds1 = time.perf_counter()

    _aj0 = time.perf_counter()
    list_data = [_inquiry_json(row, conv, daily_seq=daily_seq_map.get(row.id)) for row, conv in rows]
    _taj = time.perf_counter()

    _ms = lambda a, b: round((b - a) * 1000, 1)
    from flask import current_app
    current_app.logger.info(
        f"[perf] list_inquiries openid={exact_openid[:8] if exact_openid else '-'} "
        f"count+query={_ms(_t0,_tq1)}ms(rows={len(rows)},total={total}) "
        f"daily_seq_batch={_ms(_ds0,_ds1)}ms "
        f"assemble={_ms(_aj0,_taj)}ms n={len(list_data)} total={_ms(_t0,_taj)}ms"
    )
    return jsonify(code=0, msg="success", data={
        "total": total, "page": page, "limit": limit,
        "list": list_data,
    })


@bp.get("/api/quote/inquiries/<int:inquiry_id>")
@require_role()
def get_inquiry(inquiry_id):
    """单条询价详情（报价处理台详情页数据源）。
    出参与 list 的行结构完全一致（复用 _inquiry_json）。"""
    row = _visible_inquiry(inquiry_id)
    if row is None:
        return jsonify(code=404, msg="询价不存在或无权限"), 404
    conv = db.session.get(Conversation, row.conversation_id)
    return jsonify(code=0, msg="success", data=_inquiry_json(row, conv))


@bp.post("/api/quote/inquiries/<int:inquiry_id>/override")
@require_role()
def save_override(inquiry_id):
    """保存行内改价覆盖（详情页改价 debounce 自动调）。

    body 可以同时传两种覆盖：
      - items: [{oe, final_price}]          — 顶层 item.final_price 覆盖（单卡顶栏改价）
      - child_overrides: [{oe, brand_name?, retail_price}] — child 级开思价改价
        后端收到后会：更新 child.retail_price → 重算 sell_price/rate → 重建话术。

    两种覆盖可同时传，后端会先应用 child_overrides（影响 child 级），
    再应用 items（影响顶层 final_price），最后重建话术落库。
    """
    row = _visible_inquiry(inquiry_id)
    if row is None:
        return jsonify(code=404, msg="询价不存在或无权限"), 404
    body = request.get_json(silent=True) or {}
    r = dict(row.price_json or {})
    pricing = dict(r.get("pricing") or {})
    rate = pricing.get("rate") or 1.0
    pitems = list(pricing.get("items") or [])

    has_child = _apply_child_overrides(pitems, body.get("child_overrides") or [], rate)

    # 手动报价（manual_quotes）：{ [oe]: [{ brand_name, price, remark, oe }] }
    # 关键：区分「没传这个字段」和「传了空 dict 表示要清空」两种情况
    has_manual_field = "manual_quotes" in body
    manual_quotes = body.get("manual_quotes") if has_manual_field else None

    # 顶层 item final_price 覆盖（兼容旧调用 + 汇总联动）
    items = body.get("items")
    cleaned = []
    if isinstance(items, list):
        for it in items:
            oe = str(it.get("oe") or "").strip()
            fp = it.get("final_price")
            if not oe:
                continue
            try:
                fp = round(float(fp), 2)
                if fp <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            cleaned.append({"oe": oe, "final_price": f"{fp:.2f}"})
        if cleaned and pitems:
            by_oe = {x["oe"]: x for x in cleaned}
            merged_total = 0.0
            for i, it in enumerate(pitems):
                oe = str(it.get("oe") or "")
                if oe in by_oe:
                    pitems[i] = {**it, "final_price": by_oe[oe]["final_price"]}
                try:
                    merged_total += float(pitems[i].get("final_price") or 0)
                except (TypeError, ValueError):
                    pass
            if merged_total > 0:
                pricing["final_price"] = f"{round(merged_total, 2):.2f}"

    if not has_child and not cleaned and not has_manual_field:
        return jsonify(code=400, msg="没有有效改价项"), 400

    # 存 override_pricing（send 时 rebuild 的输入）
    ov = {"items": cleaned, "child_overrides": body.get("child_overrides") or []}
    if has_manual_field:
        ov["manual_quotes"] = manual_quotes or {}
    row.override_pricing = ov

    pricing["items"] = pitems
    # 重建话术（items、child、手动报价都可能变了）
    pricing["text"] = _quote_text(row, r.get("car"), pitems,
                                                 pricing.get("level"), rate,
                                                 manual_quotes=manual_quotes if has_manual_field else None)
    r["pricing"] = pricing
    row.price_json = r

    db.session.commit()
    _notify_changed(row)
    conv = db.session.get(Conversation, row.conversation_id)
    return jsonify(code=0, msg="success", data=_inquiry_json(row, conv))


def _apply_child_overrides(pitems, child_overrides, rate):
    """把 child_overrides 应用到 pitems 的 product.child 里。

    child_overrides 格式：[{oe, brand_name?, retail_price}]
    匹配：先按 oe 找到 item.product，再按 brand_name 匹配 child（或找第一个）。
    应用后自动重算 sell_price / sell_price_fmt / retail_price_fmt。
    返回 True 表示有实际改动。
    """
    if not child_overrides or not isinstance(child_overrides, list):
        return False
    changed = False
    for co in child_overrides:
        oe = str(co.get("oe") or "").strip()
        bname = str(co.get("brand_name") or "").strip()
        try:
            retail = round(float(co.get("retail_price") or 0), 2)
            if retail <= 0:
                continue
        except (TypeError, ValueError):
            continue

        for it in pitems:
            if str(it.get("oe") or "") != oe:
                continue
            product = it.get("product")
            if not product:
                continue
            children = list(product.get("child") or [])
            target_idx = None
            for ci, c in enumerate(children):
                if bname and str(c.get("brand_name") or "").strip() == bname:
                    target_idx = ci
                    break
                elif not bname:
                    target_idx = ci  # 没指定品牌 → 改第一个
                    break
            if target_idx is None:
                continue
            old = children[target_idx]
            sell_f = retail * (float(rate) if rate else 1.0)
            new_child = {
                **old,
                "retail_price": f"{retail:.2f}",
                "retail_price_fmt": f"¥{retail:.0f}",
                "sell_price": f"{sell_f:.2f}",
                "sell_price_fmt": f"¥{sell_f:.0f}",
            }
            children[target_idx] = new_child
            product["child"] = children
            it["product"] = product
            changed = True
    return changed


@bp.get("/api/quote/inquiries/<int:inquiry_id>/explosion")
@require_role()
def get_explosion(inquiry_id):
    """查询单个配件的爆炸图（前端点击询价列表中的爆炸图按钮调用）。

    从 price_json.car 取 vin / carBrandCode，结合前端传入的 oe 查询爆炸图。
    上游不稳定（实测 502 / 空返回），失败降级返回 {partImagesList: None}。

    Query: oe=xxx  必填，目标配件的 OE 号
    """
    row = _visible_inquiry(inquiry_id)
    if row is None:
        return jsonify(code=404, msg="询价不存在或无权限"), 404
    oe = (request.args.get("oe") or "").strip()
    if not oe:
        return jsonify(code=400, msg="oe 必填"), 400

    r = row.price_json or {}
    car = r.get("car") or {}
    vin = car.get("vin") or row.vin or ""
    brand_code = car.get("carBrandCode") or ""
    if not vin:
        return jsonify(code=400, msg="该询价无 VIN，无法查询爆炸图"), 400

    try:
        pi = qq_client.part_images(vin, oe)
        rows = pi if isinstance(pi, list) else []
        image_id = rows[0].get("imageId") if rows and isinstance(rows[0], dict) else ""
        if not image_id:
            return jsonify(code=0, msg="success", data={"partImagesList": None})
        data = qq_client.part_images_list(vin, image_id, oe, brand_code)
        result = data if isinstance(data, list) and data else None
        return jsonify(code=0, msg="success", data={"partImagesList": result})
    except qq_client.QuoteApiError as exc:
        # 上游异常 → 降级为空，不拖垮前端
        return jsonify(code=0, msg="success", data={"partImagesList": None, "error": str(exc)})


def _visible_inquiry(inquiry_id):
    """当前登录人可见的询价行（绑定设备口径与列表一致）；不存在/跨设备返回 None。"""
    openids = user_openids(g.current_user.id)
    if not openids:
        return None
    return (
        db.session.query(QuoteInquiry)
        .join(Conversation, QuoteInquiry.conversation_id == Conversation.id)
        .filter(
            QuoteInquiry.id == inquiry_id,
            QuoteInquiry.deleted_at.is_(None),
            Conversation.deleted_at.is_(None),
            Conversation.openid.in_(openids),
        )
        .first()
    )


def _inquiry_payload(row):
    """动作后的行出参（会话行按 id 重取，_inquiry_json 签名保持不变）。"""
    return _inquiry_json(row, db.session.get(Conversation, row.conversation_id))


def _notify_changed(row):
    """询价状态变更广播（拓展栏 feed 静默 refresh）。"""
    notify_inquiry([row])


@bp.post("/api/quote/inquiries/<int:inquiry_id>/send")
@require_role()
def send_inquiry(inquiry_id):
    """人工发送报价（预览流动作）：可选 body.price 改价 → 话术联动 → 图前文后发出。

    已报价询价允许重发（场景：改价后重新报价），下发失败转 review 返 502。
    """
    if not SEND_ENABLED:
        return jsonify(code=403, msg="发送功能未启用（.env 改 SEND_ENABLED 后重启）"), 403
    row = _visible_inquiry(inquiry_id)
    if row is None:
        return jsonify(code=404, msg="询价不存在"), 404

    body = request.get_json(silent=True) or {}
    price = body.get("price")
    if price is not None:
        try:
            price = round(float(price), 2)
        except (TypeError, ValueError):
            return jsonify(code=400, msg="price 必须是数字"), 400
        if price <= 0:
            return jsonify(code=400, msg="price 必须大于 0"), 400

    # 重建话术优先级：override_pricing（人工行内改价）> body.price（单卡顶栏改价）> 原始话术
    text = rebuild_quote_text_with_override(row, price)
    if not (text or "").strip():
        return jsonify(code=400, msg="暂无报价话术可发送"), 400

    if not quote_sender.send_manual(row, text, operator=g.current_user):
        err = (row.price_json or {}).get("error") or "发送失败"
        db.session.commit()  # review 状态与 error 原因落库
        _notify_changed(row)  # 失败也转了 review，前端需刷新状态
        return jsonify(code=502, msg=err), 502
    db.session.commit()
    _notify_changed(row)
    return jsonify(code=0, msg="success", data=_inquiry_payload(row))


@bp.post("/api/quote/inquiries/<int:inquiry_id>/ignore")
@require_role()
def ignore_inquiry(inquiry_id):
    """人工忽略询价（预览流动作）：置 ignored；已报价拒绝 409。"""
    row = _visible_inquiry(inquiry_id)
    if row is None:
        return jsonify(code=404, msg="询价不存在"), 404
    if row.status == QuoteInquiry.ST_SENT:
        return jsonify(code=409, msg="已报价的询价不能忽略"), 409
    row.status = QuoteInquiry.ST_IGNORED
    db.session.commit()
    _notify_changed(row)
    return jsonify(code=0, msg="success", data=_inquiry_payload(row))


def _inquiry_json(row, conv, daily_seq=None):
    """询价行出参：会话名走脱敏（与工作台一致），wxid 绝不外带。

    daily_seq 可选：列表接口批量预计算传入，单点接口不传则现场跑 COUNT SQL。
    """
    name = anonymize.resolved_name(conv.name, conv.wxid)

    # 当天序号：优先用批量预计算；没有就单条 COUNT（单点接口走这里）
    if daily_seq is None:
        daily_seq = row.id
        if row.created_at:
            try:
                day_start = row.created_at.replace(hour=0, minute=0, second=0, microsecond=0)
                day_end = day_start + _td(days=1)
                daily_seq = db.session.query(_f.count(QuoteInquiry.id)).filter(
                    QuoteInquiry.deleted_at.is_(None),
                    QuoteInquiry.created_at >= day_start,
                    QuoteInquiry.created_at < day_end,
                    QuoteInquiry.id <= row.id,
                ).scalar() or row.id
            except Exception:
                daily_seq = row.id

    return {
        "id": row.id,
        "daily_seq": int(daily_seq),
        "conversation_id": row.conversation_id,
        "message_id": int(row.message_id) if row.message_id else None,
        "conversation_name": name or anonymize.anon_label(conv.wxid),
        "chat_type": conv.chat_type,
        "sender_name": row.sender_name or "",
        "vin": row.vin or "",
        "part_name": row.part_name or "",
        "oem_no": row.oem_no or "",
        "quoted": bool(row.quoted),
        "inquiry_time": row.inquiry_time or "",
        "inquiry_content": row.inquiry_content or "",
        "status": row.status,
        "status_label": QuoteInquiry.STATUS_LABELS.get(row.status, "未知"),
        "price_json": row.price_json,
        "override_pricing": row.override_pricing or {},
        "sent_at": row.sent_at.strftime("%Y-%m-%d %H:%M:%S") if row.sent_at else None,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
    }
