"""CRM 客户关联代理层：前端调 wx_app 后端，wx_app 用 Contact.wxid 作为 chat_openid 转发到 beihuo_system-main。

调用链：
  前端 (contact_id, partner_id) → wx_app backend → 查 Contact.wxid → 拼 chat_openid → beihuo /new/api/chat/*

设计点：
- chat_openid = Contact.wxid（beihuo 侧只把它当字符串锚点存，不解析语义）
- 全部 5 个接口（bind/unbind/relations/partners/search/resolve_universe）都走同一个 beihuo 基址
- beihuo 不可达时优雅降级：返回 code=503 + 明确提示
"""
import requests as http
from flask import Blueprint, g, jsonify, request

from backend.config import BEIHUO_BASE_URL, BEIHUO_TIMEOUT
from backend.models.contact import Contact
from backend.models.conversation import Conversation
from backend.services.auth import require_role

bp = Blueprint("chat_relations", __name__, url_prefix="/api/chat-relations")

BEIHUO_CHAT_PREFIX = "/new/api/chat"


def _beihuo_call(method, path, params=None, json_body=None):
    """统一调 beihuo HTTP 接口，捕获网络/JSON 异常。
    返回 (body, err)，err 为 None 表示成功。"""
    try:
        if method.upper() == "GET":
            resp = http.get(f"{BEIHUO_BASE_URL}{path}", params=params, timeout=BEIHUO_TIMEOUT)
        else:
            resp = http.post(f"{BEIHUO_BASE_URL}{path}", json=json_body, timeout=BEIHUO_TIMEOUT)
        body = resp.json()
    except http.RequestException as e:
        return None, {"code": 503, "msg": f"CRM 服务不可用: {e}"}
    except ValueError:
        return None, {"code": 502, "msg": "CRM 服务返回非 JSON"}
    return body, None


def _resolve_wxid(row_id):
    """前端传的 id 有两套来源：
    - 正数  → contact 表自增 id（中间方同步的全量联系人）
    - 负数  → 补集会话行，取 conversation 表自增 id 取负
    两边都要兜底查 wxid，beihuo 侧只认 wxid。"""
    if row_id > 0:
        c = Contact.query.filter_by(id=row_id, deleted_at=None).first()
        if not c:
            return None, {"code": 400, "msg": "联系人不存在"}
        if not c.wxid:
            return None, {"code": 400, "msg": "该联系人尚未同步微信ID，无法绑定"}
        return c.wxid, None

    conv_id = -row_id
    conv = Conversation.query.filter_by(id=conv_id).first()
    if not conv:
        return None, {"code": 400, "msg": "会话不存在"}
    if not conv.wxid:
        return None, {"code": 400, "msg": "该会话尚未关联微信ID"}
    return conv.wxid, None


def _beihuo_to_front(body, err):
    """beihuo 接口返回 {code:200, msg, data}，但 wx_app 前端约定 code=0 才成功。
    这里把 beihuo 的 200/非200 翻译成 wx_app 的 0/非0。"""
    if err:
        return jsonify(code=err["code"], msg=err["msg"], data=None), err["code"]
    if not body:
        return jsonify(code=502, msg="CRM 服务返回空响应", data=None), 502
    if body.get("code") != 200:
        return jsonify(code=body.get("code", 500), msg=body.get("msg", "CRM 业务错误"), data=None), 200
    return jsonify(code=0, msg=body.get("msg", "success"), data=body.get("data"))


# ============ 查询绑定（前端进入联系人详情自动拉）============

@bp.get("")
@require_role()
def list_relations():
    """查询某联系人已绑定的 CRM 客户：?row_id=N（正=contact 表 / 负=会话补集）。"""
    row_id = request.args.get("row_id", type=int)
    if not row_id:
        return jsonify(code=400, msg="缺少 row_id"), 400

    chat_openid, err = _resolve_wxid(row_id)
    if err:
        return jsonify(**err), err["code"]

    body, err = _beihuo_call("GET", f"{BEIHUO_CHAT_PREFIX}/relations", params={"openid": chat_openid})
    return _beihuo_to_front(body, err)


# ============ 建立绑定 ============

@bp.post("/bind")
@require_role()
def bind_relation():
    """建立绑定：{row_id, partner_id, bind_remark?}"""
    payload = request.get_json(silent=True) or {}
    row_id = payload.get("row_id")
    partner_id = payload.get("partner_id")
    if not row_id or not partner_id:
        return jsonify(code=400, msg="缺少 row_id 或 partner_id"), 400

    chat_openid, err = _resolve_wxid(row_id)
    if err:
        return jsonify(**err), err["code"]

    body, err = _beihuo_call(
        "POST", f"{BEIHUO_CHAT_PREFIX}/relations/bind",
        json_body={
            "chat_openid": chat_openid,
            "chat_app": "wx_app",
            "partner_id": partner_id,
            "bind_remark": payload.get("bind_remark", ""),
        },
    )
    return _beihuo_to_front(body, err)


# ============ 解绑 ============

@bp.post("/unbind")
@require_role()
def unbind_relation():
    """解绑：{row_id, partner_id}"""
    payload = request.get_json(silent=True) or {}
    row_id = payload.get("row_id")
    partner_id = payload.get("partner_id")
    if not row_id or not partner_id:
        return jsonify(code=400, msg="缺少 row_id 或 partner_id"), 400

    chat_openid, err = _resolve_wxid(row_id)
    if err:
        return jsonify(**err), err["code"]

    body, err = _beihuo_call(
        "POST", f"{BEIHUO_CHAT_PREFIX}/relations/unbind",
        json_body={
            "chat_openid": chat_openid,
            "chat_app": "wx_app",
            "partner_id": partner_id,
        },
    )
    return _beihuo_to_front(body, err)


# ============ CRM 客户搜索（弹窗选 partner）============

@bp.get("/partners/search")
@require_role()
def search_partners():
    """CRM 客户模糊搜索：?keyword=xxx&limit=20"""
    keyword = (request.args.get("keyword") or "").strip()
    if not keyword:
        return jsonify(code=400, msg="请输入搜索关键词"), 400

    params = {"keyword": keyword}
    limit = request.args.get("limit", type=int)
    if limit:
        params["limit"] = limit

    body, err = _beihuo_call("GET", f"{BEIHUO_CHAT_PREFIX}/partners/search", params=params)
    return _beihuo_to_front(body, err)
