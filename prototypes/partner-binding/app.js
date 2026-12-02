/* app.js — CRM 客户关联原型交互逻辑
   完整流程：
   1. 打开详情 → 调用 GET /relations?openid=xxx → 展示已绑定客户列表
   2. 点击「绑定客户」→ 弹窗 → 输入关键词 → GET /partners/search → 选择客户
   3. 填写备注（可选）→ POST /relations/bind → 关闭弹窗 → 刷新列表
   4. 点击某条绑定的「解绑」→ 确认 → POST /relations/unbind → 刷新列表
*/

/* ==================== 全局状态 ==================== */
const state = {
  currentFriend: null,     // 当前选中好友对象
  currentBindings: [],     // 当前已绑定客户列表
  bindModalOpen: false,
  selectedPartner: null,   // 弹窗中选中的 partner 对象
  confirmTarget: null,     // 解绑确认弹窗的目标 { partner_id, fullname }
  searchTimer: null,       // 搜索防抖
};

/* ==================== 工具函数 ==================== */
function $(sel, root = document) { return root.querySelector(sel); }
function $$(sel, root = document) { return [...root.querySelectorAll(sel)]; }

function showToast(msg, type = '') {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast ' + type;
  t.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => { t.hidden = true; }, 2200);
}

function openModal(id) {
  const m = document.getElementById(id);
  m.hidden = false;
  // Lucide 重绘动态插入的 icons
  if (window.lucide) window.lucide.createIcons();
}
function closeModal(id) {
  const m = document.getElementById(id);
  m.hidden = true;
}

/* ==================== 左栏 · 通讯录渲染 ==================== */
function renderList(filter = '') {
  const list = $('#list');
  const kw = filter.trim().toLowerCase();
  const filtered = FRIENDS.filter((f) => {
    if (!kw) return true;
    return (
      f.name.toLowerCase().includes(kw) ||
      f.alias.toLowerCase().includes(kw) ||
      f.openid.toLowerCase().includes(kw)
    );
  });

  // 按首字母分组
  const groups = {};
  filtered.forEach((f) => {
    const letter = (f.name[0] || '?').toUpperCase();
    if (!groups[letter]) groups[letter] = [];
    groups[letter].push(f);
  });
  const sortedLetters = Object.keys(groups).sort();

  list.innerHTML = sortedLetters.map((letter) => `
    <div class="letter-head">${letter}</div>
    ${groups[letter].map((f) => renderItem(f)).join('')}
  `).join('');

  if (!filtered.length) {
    list.innerHTML = `<div class="partner-empty">
      <div class="ic" style="display:inline-flex;"><i data-lucide="search-x"></i></div>
      <div>未找到匹配的好友</div>
    </div>`;
  }

  $('#cnt-friends').textContent = filtered.length;
  if (window.lucide) window.lucide.createIcons();

  // 绑定点击事件
  $$('.item', list).forEach((el) => {
    el.addEventListener('click', () => {
      const id = Number(el.dataset.id);
      const friend = FRIENDS.find((f) => f.id === id);
      if (friend) selectFriend(friend);
    });
  });
}

function renderItem(f) {
  const isCurrent = state.currentFriend && state.currentFriend.id === f.id;
  const hasBindings = (BINDINGS[f.openid] || []).length > 0;
  return `
    <div class="item${isCurrent ? ' active' : ''}" data-id="${f.id}">
      <div class="avatar" style="background:${avatarColorById(f.id)}">${f.name[0]}</div>
      <div class="item-body">
        <div class="row1">
          <span class="name">${f.name}</span>
          ${hasBindings ? '<span class="bind-badge">已关联</span>' : ''}
        </div>
        <div class="row2">
          <span class="preview">${f.alias}</span>
        </div>
      </div>
    </div>
  `;
}

/* ==================== 选中好友 → 渲染详情 ==================== */
async function selectFriend(friend) {
  state.currentFriend = friend;
  state.currentBindings = [];

  // 刷新左栏 active 状态
  renderList($('#q').value);

  // 渲染详情骨架（先显示 loading）
  renderDetailSkeleton(friend);

  // 调用 GET /relations?openid=xxx
  const res = await MockAPI.queryBindingsByOpenid(friend.openid);
  if (res.code === 200) {
    state.currentBindings = res.data.list;
  } else {
    showToast(res.msg || '加载绑定关系失败', 'error');
  }

  renderDetail(friend);
}

function renderDetailSkeleton(f) {
  const detail = $('#detail');
  detail.innerHTML = `
    <div class="detail">
      <div class="d-head">
        <div class="avatar big" style="background:${avatarColorById(f.id)}">${f.name[0]}</div>
        <div class="d-title">
          <div class="d-name">${f.name}</div>
          <div class="d-sub">${f.alias}</div>
        </div>
        <span class="type-chip">好友</span>
      </div>

      <div class="d-sec"><span class="ic"><i data-lucide="user"></i></span>账号信息</div>
      <div class="kv">
        <div class="kv-row"><span class="kv-k">openid</span><span class="kv-v num" style="font-size:11px;">${f.openid}</span></div>
        <div class="kv-row"><span class="kv-k">最近活跃</span><span>${f.last_msg_at}</span></div>
      </div>

      <div class="d-sec"><span class="ic"><i data-lucide="building-2"></i></span>关联 CRM 客户（M:N）</div>
      <div class="bind-section">
        <div class="bind-head">
          <div class="bind-title">
            <span class="ic"><i data-lucide="link"></i></span>
            CRM 客户关联
          </div>
          <div class="bind-count num">加载中…</div>
        </div>
        <div class="bind-loading">
          <div class="spinner"></div>
          <span>正在查询已绑定的 CRM 客户…</span>
        </div>
      </div>
    </div>
  `;
  if (window.lucide) window.lucide.createIcons();
}

function renderDetail(f) {
  const detail = $('#detail');
  const bindings = state.currentBindings;

  const bindingHTML = bindings.length === 0
    ? `
      <div class="bind-empty">
        <div style="font-size:28px;color:var(--c-border-strong);margin-bottom:4px;">📇</div>
        <div>当前微信用户尚未关联任何 CRM 客户</div>
        <div style="margin-top:6px;font-size:11px;color:var(--c-text-sub);">点击下方「绑定客户」按钮开始关联</div>
      </div>
    `
    : `
      <div class="bind-list">
        ${bindings.map((b) => renderBindCard(b)).join('')}
      </div>
    `;

  detail.innerHTML = `
    <div class="detail">
      <!-- ===== 头部 ===== -->
      <div class="d-head">
        <div class="avatar big" style="background:${avatarColorById(f.id)}">${f.name[0]}</div>
        <div class="d-title">
          <div class="d-name">${f.name}</div>
          <div class="d-sub">匿名标识：${f.alias}</div>
        </div>
        <span class="type-chip">好友</span>
      </div>

      <!-- ===== 账号信息 ===== -->
      <div class="d-sec"><span class="ic"><i data-lucide="user-round"></i></span>账号信息</div>
      <div class="kv">
        <div class="kv-row"><span class="kv-k">openid</span><span class="kv-v num" style="font-size:11px;">${f.openid}</span></div>
        <div class="kv-row"><span class="kv-k">最近活跃</span><span>${f.last_msg_at}</span></div>
      </div>

      <!-- ===== CRM 客户关联区（核心新增模块）===== -->
      <div class="d-sec"><span class="ic"><i data-lucide="building-2"></i></span>关联 CRM 客户（M:N）</div>

      <div class="bind-section">
        <div class="bind-head">
          <div class="bind-title">
            <span class="ic"><i data-lucide="link"></i></span>
            CRM 客户关联
            <span class="bind-count num" id="bind-count">${bindings.length} 个已绑定</span>
          </div>
          <button class="btn primary" id="open-bind-modal" type="button">
            <span class="ic"><i data-lucide="plus"></i></span>
            绑定客户
          </button>
        </div>

        ${bindingHTML}
      </div>

      <!-- ===== 操作按钮 ===== -->
      <div style="display:flex;gap:8px;padding:16px 20px 20px;margin-top:6px;border-top:1px solid var(--c-border);background:#fafbfd;">
        <button class="btn primary" type="button" style="flex:1;justify-content:center;">
          <span class="ic"><i data-lucide="message-circle"></i></span>
          发起会话
        </button>
      </div>
    </div>
  `;

  if (window.lucide) window.lucide.createIcons();

  // 绑定事件
  $('#open-bind-modal')?.addEventListener('click', openBindModal);
  $$('.unbind-btn', detail).forEach((btn) => {
    btn.addEventListener('click', () => {
      const pid = Number(btn.dataset.pid);
      const pname = btn.dataset.pname;
      confirmUnbind(pid, pname);
    });
  });
}

function renderBindCard(b) {
  const levelCls = levelClass(b.level_name);
  const color = avatarColorById(b.partner_id);
  return `
    <div class="bind-card">
      <div class="cust-avatar" style="background:${color}">${(b.fullname || '?')[0]}</div>
      <div class="cust-info">
        <div class="cust-name">${b.fullname}</div>
        <div class="cust-meta">
          <span><span class="level-tag ${levelCls}">${b.level_name}</span></span>
          <span class="dot-sep"></span>
          <span>${b.region}</span>
          <span class="dot-sep"></span>
          <span>ID <span class="cust-num num">${b.partner_id}</span></span>
        </div>
        ${b.bind_remark ? `<div style="margin-top:4px;font-size:11px;color:var(--c-warn);">📝 ${escapeHtml(b.bind_remark)}</div>` : ''}
        <div class="bind-time">
          <span class="ic" style="display:inline-flex;margin-right:3px;vertical-align:middle;"><i data-lucide="clock" style="width:10px;height:10px;"></i></span>
          绑定于 ${b.bind_time}
        </div>
      </div>
      <div class="bind-actions">
        <button class="btn small danger-ghost unbind-btn" data-pid="${b.partner_id}" data-pname="${escapeHtml(b.fullname)}" type="button">
          <span class="ic"><i data-lucide="unlink" style="width:11px;height:11px;"></i></span>
          解绑
        </button>
      </div>
    </div>
  `;
}

/* ==================== 绑定弹窗逻辑 ==================== */
function openBindModal() {
  state.bindModalOpen = true;
  state.selectedPartner = null;
  $('#partner-search').value = '';
  $('#remark-row').hidden = true;
  $('#bind-remark').value = '';
  $('#bind-confirm').disabled = true;
  $('#partner-list').innerHTML = `
    <div class="partner-empty">
      <div class="ic" style="display:inline-flex;"><i data-lucide="search"></i></div>
      <div>输入关键词搜索 CRM 客户</div>
      <div style="font-size:11px;color:var(--c-border-strong);margin-top:4px;">可按客户名称、简称、联系人、电话或 ID 搜索</div>
    </div>
  `;
  openModal('bind-modal');
}

function closeBindModal() {
  state.bindModalOpen = false;
  closeModal('bind-modal');
}

/* 搜索（防抖 300ms） */
function onSearchInput(e) {
  const kw = e.target.value.trim();
  clearTimeout(state.searchTimer);

  if (!kw) {
    $('#partner-list').innerHTML = `
      <div class="partner-empty">
        <div class="ic" style="display:inline-flex;"><i data-lucide="search"></i></div>
        <div>输入关键词搜索 CRM 客户</div>
      </div>
    `;
    $('#remark-row').hidden = true;
    $('#bind-confirm').disabled = true;
    state.selectedPartner = null;
    if (window.lucide) window.lucide.createIcons();
    return;
  }

  $('#partner-list').innerHTML = `
    <div class="partner-loading">
      <div class="spinner"></div>
      <span>搜索中…</span>
    </div>
  `;

  state.searchTimer = setTimeout(async () => {
    const res = await MockAPI.searchPartners(kw);
    if (res.code !== 200) {
      $('#partner-list').innerHTML = `<div class="partner-empty" style="color:var(--c-danger);">${res.msg}</div>`;
      return;
    }
    renderSearchResults(res.data.list);
  }, 280);
}

function renderSearchResults(partners) {
  const listEl = $('#partner-list');
  if (!partners.length) {
    listEl.innerHTML = `
      <div class="partner-empty">
        <div class="ic" style="display:inline-flex;"><i data-lucide="search-x"></i></div>
        <div>未找到匹配的 CRM 客户</div>
        <div style="font-size:11px;color:var(--c-border-strong);margin-top:4px;">尝试换个关键词</div>
      </div>
    `;
    $('#remark-row').hidden = true;
    $('#bind-confirm').disabled = true;
    state.selectedPartner = null;
    if (window.lucide) window.lucide.createIcons();
    return;
  }

  const openid = state.currentFriend.openid;
  listEl.innerHTML = partners.map((p) => {
    const bound = MockAPI.isAlreadyBound(openid, p.partner_id);
    const levelCls = levelClass(p.level_name);
    const color = avatarColorById(p.partner_id);
    const selected = state.selectedPartner && state.selectedPartner.partner_id === p.partner_id;
    return `
      <div class="partner-item${bound ? ' already-bound' : ''}${selected ? ' selected' : ''}"
           data-pid="${p.partner_id}"
           data-bound="${bound}"
           style="${bound ? '' : 'cursor:pointer;'}">
        <div class="cust-avatar" style="background:${color}">${(p.short_name || p.fullname)[0]}</div>
        <div class="partner-info">
          <div class="partner-name">
            ${p.fullname}
            <span class="level-tag ${levelCls}">${p.level_name}</span>
          </div>
          <div class="partner-meta">
            <span>${p.contacts || '—'}</span>
            ${p.contacts_phone ? `<span class="dot-sep"></span><span class="num">${p.contacts_phone}</span>` : ''}
            <span class="dot-sep"></span><span>${p.region}</span>
            <span class="dot-sep"></span><span class="num" style="color:var(--c-border-strong);">ID ${p.partner_id}</span>
          </div>
        </div>
        ${bound
          ? '<span class="bound-tag">已绑定</span>'
          : `<div class="partner-check"></div>`}
      </div>
    `;
  }).join('');

  if (window.lucide) window.lucide.createIcons();

  // 绑定点击选择事件
  $$('.partner-item', listEl).forEach((el) => {
    el.addEventListener('click', () => {
      const bound = el.dataset.bound === 'true';
      if (bound) return;

      const pid = Number(el.dataset.pid);
      const partner = partners.find((p) => p.partner_id === pid);
      if (!partner) return;

      // 切换选中
      if (state.selectedPartner && state.selectedPartner.partner_id === pid) {
        state.selectedPartner = null;
        el.classList.remove('selected');
        $('#bind-confirm').disabled = true;
        $('#remark-row').hidden = true;
      } else {
        state.selectedPartner = partner;
        $$('.partner-item', listEl).forEach((x) => x.classList.remove('selected'));
        el.classList.add('selected');
        $('#bind-confirm').disabled = false;
        $('#remark-row').hidden = false;
      }
    });
  });
}

/* 确认绑定 */
async function confirmBind() {
  if (!state.selectedPartner || !state.currentFriend) return;
  const btn = $('#bind-confirm');
  btn.disabled = true;
  btn.innerHTML = `<div class="spinner"></div> 绑定中…`;

  const res = await MockAPI.bindRelation({
    chat_openid: state.currentFriend.openid,
    partner_id: state.selectedPartner.partner_id,
    bind_remark: $('#bind-remark').value.trim(),
  });

  if (res.code === 200) {
    showToast(res.msg, 'success');
    closeBindModal();
    // 刷新详情
    await selectFriend(state.currentFriend);
  } else {
    showToast(res.msg || '绑定失败', 'error');
    btn.disabled = false;
    btn.innerHTML = `<span class="ic"><i data-lucide="check"></i></span> 确认绑定`;
    if (window.lucide) window.lucide.createIcons();
  }
}

/* ==================== 解绑确认逻辑 ==================== */
function confirmUnbind(partner_id, partner_name) {
  state.confirmTarget = { partner_id, fullname: partner_name };
  $('#confirm-partner-name').textContent = partner_name;
  openModal('confirm-modal');
}

async function doUnbind() {
  if (!state.confirmTarget || !state.currentFriend) return;
  const btn = $('#confirm-ok');
  btn.disabled = true;
  btn.innerHTML = `<div class="spinner"></div> 解绑中…`;

  const res = await MockAPI.unbindRelation({
    chat_openid: state.currentFriend.openid,
    partner_id: state.confirmTarget.partner_id,
  });

  closeModal('confirm-modal');
  state.confirmTarget = null;

  if (res.code === 200) {
    showToast(res.msg, 'success');
    await selectFriend(state.currentFriend);
  } else {
    showToast(res.msg || '解绑失败', 'error');
  }
  if (window.lucide) window.lucide.createIcons();
}

/* ==================== 初始化 ==================== */
function init() {
  // 渲染列表
  renderList();

  // 默认选中第一个好友
  selectFriend(FRIENDS[0]);

  // 搜索框输入
  $('#q').addEventListener('input', (e) => renderList(e.target.value));

  // === 绑定弹窗事件 ===
  $('#bind-modal-close').addEventListener('click', closeBindModal);
  $('#bind-cancel').addEventListener('click', closeBindModal);
  $('#partner-search').addEventListener('input', onSearchInput);
  $('#bind-confirm').addEventListener('click', confirmBind);

  // === 解绑确认弹窗事件 ===
  $('#confirm-modal-close').addEventListener('click', () => {
    state.confirmTarget = null;
    closeModal('confirm-modal');
  });
  $('#confirm-cancel').addEventListener('click', () => {
    state.confirmTarget = null;
    closeModal('confirm-modal');
  });
  $('#confirm-ok').addEventListener('click', doUnbind);

  // Esc 关闭弹窗
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!$('#bind-modal').hidden) closeBindModal();
    else if (!$('#confirm-modal').hidden) { state.confirmTarget = null; closeModal('confirm-modal'); }
  });

  // 首次 Lucide 初始化
  if (window.lucide) window.lucide.createIcons();
}

/* 工具函数 */
function escapeHtml(str) {
  if (!str) return '';
  const div = document.createElement('div');
  div.textContent = String(str);
  return div.innerHTML;
}

/* 启动 */
document.addEventListener('DOMContentLoaded', init);
