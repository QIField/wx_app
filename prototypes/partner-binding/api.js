/* api.js — 对接三方客户关联接口 v2 的 mock 实现
   所有函数返回 Promise，模拟网络延迟（150~350ms）
   实际项目中替换为 fetch(`http://<host>:<port>/new/api/chat/...`) 即可 */

function delay(ms = 200) {
  return new Promise((res) => setTimeout(res, Math.random() * ms + 80));
}

/* ===== 1. 查询绑定关系 GET /relations ===== */
/* 模拟：GET /relations?openid=xxx */
async function queryBindingsByOpenid(openid) {
  await delay();
  const list = BINDINGS[openid] || [];
  return { code: 200, msg: 'success', data: { list } };
}

/* ===== 2. CRM 客户搜索 GET /partners/search ===== */
/* 模拟：GET /partners/search?keyword=xxx */
async function searchPartners(keyword, limit = 20) {
  await delay(250);
  if (!keyword || !keyword.trim()) {
    return { code: 400, msg: '请输入搜索关键词', data: null };
  }
  const kw = keyword.trim().toLowerCase();
  const hits = PARTNERS.filter((p) => {
    return (
      p.fullname.toLowerCase().includes(kw) ||
      p.short_name.toLowerCase().includes(kw) ||
      p.contacts.toLowerCase().includes(kw) ||
      p.contacts_phone.includes(kw) ||
      String(p.partner_id).includes(kw) ||
      p.region.includes(kw)
    );
  });
  return {
    code: 200,
    msg: 'success',
    data: { list: hits.slice(0, limit) },
  };
}

/* ===== 3. 建立绑定 POST /relations/bind ===== */
async function bindRelation({ chat_openid, partner_id, bind_remark = '' }) {
  await delay();

  // 校验 partner_id 是否存在
  const partner = PARTNERS.find((p) => p.partner_id === partner_id);
  if (!partner) {
    return { code: 400, msg: 'CRM客户不存在（可能已被删除），请重新选择', data: null };
  }
  if (!chat_openid) {
    return { code: 400, msg: '缺少聊天客户标识 (chat_openid)', data: null };
  }

  // 获取或初始化该 openid 的绑定列表
  if (!BINDINGS[chat_openid]) BINDINGS[chat_openid] = [];
  const list = BINDINGS[chat_openid];

  // 幂等检查：已存在则直接返回
  const exists = list.find((b) => b.partner_id === partner_id);
  if (exists) {
    return { code: 200, msg: '已关联（幂等）', data: { chat_openid, partner_id, bound: true } };
  }

  // 新增绑定
  list.push({
    partner_id: partner.partner_id,
    fullname: partner.fullname,
    level_name: partner.level_name,
    region: partner.region,
    bind_remark: bind_remark || null,
    bind_time: now(),
  });

  return {
    code: 200,
    msg: '关联成功',
    data: { chat_openid, partner_id, bound: true },
  };
}

/* ===== 4. 解绑 POST /relations/unbind ===== */
async function unbindRelation({ chat_openid, partner_id }) {
  await delay();

  const list = BINDINGS[chat_openid] || [];
  const idx = list.findIndex((b) => b.partner_id === partner_id);
  if (idx === -1) {
    return { code: 400, msg: '该绑定关系不存在，可能已被解绑', data: null };
  }

  list.splice(idx, 1);
  if (list.length === 0) delete BINDINGS[chat_openid];

  return {
    code: 200,
    msg: '已解绑',
    data: { chat_openid, partner_id, unbound: true },
  };
}

/* ===== 辅助：检查客户是否已绑定到某 openid ===== */
function isAlreadyBound(openid, partner_id) {
  const list = BINDINGS[openid] || [];
  return list.some((b) => b.partner_id === partner_id);
}

/* 导出为全局 */
window.MockAPI = {
  queryBindingsByOpenid,
  searchPartners,
  bindRelation,
  unbindRelation,
  isAlreadyBound,
};
