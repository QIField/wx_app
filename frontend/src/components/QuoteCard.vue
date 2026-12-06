<script setup>
/** QuoteCard.vue —— v3 工业仪表板卡。
 *
 * 收起态：询价单号（大） + 询价人 + 状态 + 时间  四元组 Header
 *         + 次行配件简述（N 项）
 * 展开态：车辆识别块 + 配件清单块（带 OE / 品牌 / 成本） + 按钮组
 *
 * 设计语言：JetBrains Mono 数字 · 藏青 #1E40AF · Slate 灰阶 · 紧凑密度
 * 后端契约（不变）：price_json.pricing.items[] / .car / .error
 */
import { computed, inject, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { ignoreQuoteInquiry } from '../api'

const props = defineProps({ inquiry: { type: Object, required: true } })
const emit = defineEmits(['refresh', 'open-detail'])

/** 聊天面板 ref —— 用于定位聊天气泡 */
const chatPanelRef = inject('chatPanelRef', null)
/** 从其他视图（contacts）调用 locateMessage 前需先切回 chat 视图，否则 ChatPanel 虽挂载但 display:none */
const ensureChatView = inject('ensureChatView', () => {})
const expanded = ref(false)

/** 展开体 ref —— JS 控制 height + display */
const bodyRef = ref(null)

/**
 * 展开/收起过渡：
 *
 * 收起态：display:none —— 彻底消除布局空间，不可能撑高
 * 展开：  display:block → height:auto 读目标高度 → 设 0 → 双 rAF → 过渡到目标
 * 收起：  height 从当前值过渡到 0 → transitionend → display:none
 *
 * 用 immediate:true 保证首次渲染就同步 display 状态。
 * 用 transitionend 监听收起完成后才设 display:none，不中断收起动画。
 */
watch(expanded, (val) => {
  const body = bodyRef.value
  if (!body) return

  if (val) {
    // === 展开 ===
    body.classList.remove('collapsing')
    body.style.display = 'block'          // 让元素进入布局
    body.style.height = 'auto'            // 读出自然高度
    const target = body.scrollHeight
    body.style.height = '0px'             // 先压到 0
    body.style.overflow = 'hidden'
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        body.style.height = target + 'px' // 触发过渡
      })
    })
  } else {
    // === 收起 ===
    body.classList.add('collapsing')
    // 如果已经 display:none（首次收起或没展开过），先恢复 display:block
    if (getComputedStyle(body).display === 'none') {
      body.style.display = 'block'
      // 恢复后先让浏览器算出当前状态的高度（此时是 auto，height 应等于 inner 高度）
      body.style.height = body.scrollHeight + 'px'
    } else {
      body.style.height = body.scrollHeight + 'px'
    }
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        body.style.height = '0px'         // 触发过渡到 0
        // 过渡完成后隐藏
        const onEnd = () => {
          body.style.display = 'none'
          body.removeEventListener('transitionend', onEnd)
        }
        body.addEventListener('transitionend', onEnd)
      })
    })
  }
}, { immediate: true })

/* ============= 分类 ============= */
const p = computed(() => props.inquiry || {})
const pj = computed(() => p.value.price_json || {})
const car = computed(() => pj.value.car || null)
const pricing = computed(() => pj.value.pricing || { items: [] })

/** 4 态分类：
 *  processing — status=0(pending) 且 price_json 还没 pricing 块 → 等待后端算报价
 *  error — price_json.error 技术异常
 *  warn — 算完了但 pricing.items 为空（无匹配产品需转人工）
 *  normal — 正常报价（pricing.items 有内容）
 */
const tpl = computed(() => {
  if (pj.value.error) return 'error'
  // price_json 完全没 pricing 块 且 状态还是 pending(0) → 还在等后端算价
  // 注意：status=1(review) 的询价本来就可能没有 price_json（分流阶段直接判为待人工）
  if (!('pricing' in pj.value) && p.value.status === 0) return 'processing'
  if (!pricing.value.items?.length) return 'warn'
  return 'normal'
})
const isProcessing = computed(() => tpl.value === 'processing')
const isError = computed(() => tpl.value === 'error')
const isWarn = computed(() => tpl.value === 'warn')

/* ============= 状态 ============= */
const STATUS_MAP = {
  0: { label: '待处理', cls: 'amber' },
  1: { label: '待审核', cls: 'amber' },
  3: { label: '已报价', cls: 'green' },
  2: { label: '拦截', cls: 'red' },
  4: { label: '已忽略', cls: 'gray' },
}
const statusChip = computed(() => {
  const s = p.value.status
  if (p.value.status_label) return { label: p.value.status_label, cls: STATUS_MAP[s]?.cls || 'amber' }
  return STATUS_MAP[s] || { label: '待处理', cls: 'amber' }
})

/* ============= 基础字段 ============= */

/** 询价单号：Q-MMDD-DDDD */
const inquiryNo = computed(() => {
  const id = p.value.id
  if (!id) return ''
  const ca = p.value.created_at || ''
  const mmdd = ca.length >= 10 ? ca.slice(5, 10).replace('-', '') : ''
  const seq = p.value.daily_seq || id
  return mmdd ? `Q-${mmdd}-${String(seq).padStart(4, '0')}` : `Q-${String(seq).padStart(4, '0')}`
})

/** 询价人（群聊显示"群 · 成员"，私聊显示姓名。后端已保证 sender_name 不含 wxid 原文） */
const customerLabel = computed(() => {
  const convName = p.value.conversation_name || ''
  const sender = p.value.sender_name || ''
  const isGroup = p.value.chat_type === 2 || (p.value.chat_type === 1 && convName && convName !== sender)
  if (isGroup && convName && sender) return `${convName} · ${sender}`
  if (isGroup && convName) return convName
  return sender || convName || '未识别'
})

/** 完整日期时间（不是只有 hh:mm） */
const timeFull = computed(() => {
  const t = p.value.inquiry_time || p.value.sent_at || p.value.created_at
  if (!t) return '—'
  return t.slice(0, 16).replace('T', ' ')  // "2026-12-03 14:08"
})

/** 车辆识别 */
const carVIN = computed(() => (car.value?.vin || p.value.vin || '').trim())
const carModelStr = computed(() => {
  if (!car.value) return '—'
  return car.value.saleModelName
    || [car.value.brandName, car.value.model, car.value.yearPattern ? `${car.value.yearPattern}款` : '', car.value.displacement, car.value.fuel].filter(Boolean).join(' ')
})
/** 是否有有效车辆识别信息：VIN 或车型至少有一个非空 */
const hasCarInfo = computed(() => {
  if (carVIN.value) return true
  if (carModelStr.value && carModelStr.value !== '—') return true
  return false
})

/** 配件清单（items 数组，展开态用） */
const partList = computed(() => {
  const items = pricing.value.items || []
  return items.map(it => ({
    oe: it.oe,
    name: it.part || it.product?.product_name || it.product?.name || it.oe,
  }))
})
const itemCount = computed(() => partList.value.length)
const itemsSummary = computed(() => {
  if (!itemCount.value) return '—'
  const names = partList.value.slice(0, 3).map(x => x.name)
  const tail = itemCount.value > 3 ? ` 等${itemCount.value}项` : ''
  return names.join(' / ') + tail
})

const quoteText = computed(() => pricing.value.text || '')

/* ============= 操作 ============= */
function toggle(e) {
  if (e.target.closest('.qc-btn')) return
  if (isProcessing.value) return  // 处理中无内容可展开
  expanded.value = !expanded.value
}
function copyText(text, okLabel) {
  if (!text) { ElMessage.warning('没有可复制内容'); return }
  navigator.clipboard.writeText(text)
    .then(() => ElMessage.success(okLabel))
    .catch(() => ElMessage.error('复制失败'))
}
async function onJumpToBubble() {
  const { conversation_id: convId, message_id: msgId } = p.value
  if (!convId) { ElMessage.warning('该询价未关联会话'); return }
  if (!chatPanelRef.value?.locateMessage) { ElMessage.error('聊天面板未就绪'); return }
  try {
    // Bug 1 补全：从 contacts 视图点过来时 ChatPanel 虽常驻但 display:none，
    // 先切回 chat 视图让 DOM 可见，scrollIntoView 才有效。
    ensureChatView()
    // Bug 2 修复：message_id 为空时只传 convId，不传 id=0（ChatPanel !0 会静默 return）。
    const payload = { convId }
    if (msgId) payload.id = msgId
    await chatPanelRef.value.locateMessage(payload)
    if (msgId) ElMessage.success('已定位到询价消息')
    else ElMessage.success('已打开会话（该询价未关联具体消息）')
  } catch (e) { ElMessage.error('定位失败：' + (e.message || '未知原因')) }
}
async function doIgnore() {
  try { await ignoreQuoteInquiry(p.value.id); ElMessage.success('已忽略'); emit('refresh') }
  catch (e) { ElMessage.error(e.message || '操作失败') }
}
function retryVIN() { ElMessage.info('重试 VIN — 后续接入后端接口') }
function openDetail() { emit('open-detail', p.value.id) }
</script>

<template>
  <li class="qc" :class="{ expanded, error: isError || isWarn, processing: isProcessing }" @click="toggle">

    <!-- ====== grid 第一行：header + sub ====== -->
    <div class="qc-main">
      <div class="qc-header">
        <!-- 1. 询价单号（大，jet mono） -->
        <span class="qc-no" v-if="inquiryNo">{{ inquiryNo }}</span>

        <!-- 2. 询价人 -->
        <span class="qc-cust" :class="{ 'is-empty': customerLabel === '未识别' }">{{ customerLabel }}</span>

        <!-- 3. 状态 pill -->
        <span class="qc-status" :class="statusChip.cls">
          <span class="qc-status-dot"></span>{{ statusChip.label }}
        </span>

        <!-- 4. 时间 -->
        <span class="qc-time num">{{ timeFull }}</span>

        <!-- 箭头 -->
        <span class="qc-arrow" :class="{ open: expanded }">
          <svg width="10" height="10" viewBox="0 0 10 10" fill="none"><path d="M2.5 3.5L5 6L7.5 3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </span>
      </div>

      <!-- 次行：加载中 / 配件简述 / 警告 / 错误 -->
      <div class="qc-sub" v-if="tpl === 'processing'">
        <span class="qc-sub-text processing">
          <span class="qc-spinner"></span>正在查询报价…
        </span>
      </div>
      <div class="qc-sub" v-else-if="tpl === 'normal'">
        <span class="qc-sub-text">{{ itemsSummary }}</span>
        <span class="qc-sub-count" v-if="itemCount > 1">{{ itemCount }} 项</span>
      </div>
      <div class="qc-sub" v-else-if="tpl === 'warn'">
        <span class="qc-sub-text warn">无匹配产品，请转人工</span>
      </div>
      <div class="qc-sub" v-else>
        <span class="qc-sub-text err">{{ pj.error || '识别异常' }}</span>
      </div>
    </div>

    <!-- ====== 展开体（JS 控制 height 过渡） ====== -->
    <div class="qc-body" ref="bodyRef">
      <div class="qc-body-inner">

        <!-- ====== 车辆识别信息（VIN 或车型至少有一个有效值才展示） ====== -->
        <div class="qc-block" v-if="hasCarInfo">
          <div class="qc-block-title">
            <span class="qc-block-num">01</span>车辆识别信息
          </div>
          <div class="qc-kv-list">
            <div class="qc-kv" v-if="carVIN">
              <span class="qc-k">VIN</span>
              <span class="qc-v num">{{ carVIN }}</span>
            </div>
            <div class="qc-kv" v-if="carModelStr && carModelStr !== '—'">
              <span class="qc-k">车型</span>
              <span class="qc-v">{{ carModelStr }}</span>
            </div>
          </div>
        </div>

        <!-- ====== 配件清单 ====== -->
        <div class="qc-block" v-if="tpl === 'normal'">
          <div class="qc-block-title">
            <span class="qc-block-num">{{ hasCarInfo ? '02' : '01' }}</span>配件清单
            <span class="qc-block-meta">{{ itemCount }} 项</span>
          </div>
          <div class="qc-parts">
            <div v-for="(it, i) in partList" :key="it.oe + i" class="qc-part">
              <span class="qc-part-num">{{ String(i + 1).padStart(2, '0') }}</span>
              <div class="qc-part-info">
                <div class="qc-part-name">{{ it.name }}</div>
                <div class="qc-part-meta">
                  <span class="qc-part-oe num" v-if="it.oe">OE {{ it.oe }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- ====== 错误详情 ====== -->
        <div class="qc-block" v-else-if="tpl === 'error'">
          <div class="qc-block-title err">
            <span class="qc-block-num">!</span>识别异常
          </div>
          <div class="qc-error-msg">{{ pj.error }}</div>
          <div class="qc-kv-list mt-sm">
            <div class="qc-kv"><span class="qc-k">VIN</span><span class="qc-v num">{{ carVIN || '—' }}</span></div>
            <div class="qc-kv"><span class="qc-k">步骤</span><span class="qc-v">{{ pj.error_step || '—' }}</span></div>
          </div>
        </div>

        <!-- ====== 按钮组 ====== -->
        <div class="qc-actions">
          <button class="qc-btn primary" @click.stop="openDetail">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
            打开详情页报价
          </button>
          <button class="qc-btn ghost" @click.stop="onJumpToBubble">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
            定位聊天气泡
          </button>
          <button class="qc-btn ghost" @click.stop="copyText(quoteText || p.inquiry_content || p.part_name, '内容已复制')">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
            复制内容
          </button>
          <button class="qc-btn ghost danger" v-if="tpl === 'error'" @click.stop="doIgnore">忽略</button>
          <button class="qc-btn ghost" v-if="tpl === 'error'" @click.stop="retryVIN">重试 VIN</button>
        </div>

      </div>   <!-- /qc-body-inner -->
    </div>     <!-- /qc-body -->
  </li>
</template>

<style scoped>
/* ============ 基础 ============ */
.qc {
  list-style: none;
  position: relative;
  background: #FFFFFF;
  border-bottom: 1px solid #E6ECF3;
  transition: background 0.12s;
}
.qc:hover { background: #FAFBFD; }

/* 左竖条：一条永恒浅灰线。
   - 始终存在，颜色稳定（error/warn → 警示红；processing → 淡蓝；其余 → 浅灰）
   - top:0; bottom:0 → 自动占满整个 .qc 高度（header + body）
   - 展开/收起由 JS 控制 height 过渡，竖条自然跟随高度变化
   - 取消 expanded / hover 颜色切换 → 视觉零"跳"感 */
.qc::before {
  content: '';
  position: absolute; left: 0; top: 0; bottom: 0; width: 3px;
  background: #CBD5E1;
  transition: background 0.2s;
}
.qc.error::before { background: #DC2626; }
.qc.processing::before { background: #60A5FA; }

/* ============ 收起 Header ============ */
.qc-main { position: relative; z-index: 1; }

.qc-header {
  display: grid;
  grid-template-columns: auto 1fr auto auto auto;
  gap: 10px; align-items: center;
  padding: 12px 18px 4px 18px;
  cursor: pointer;
  min-height: 44px;
}

/* 询价单号（大，jet mono） */
.qc-no {
  font-family: 'JetBrains Mono', 'SF Mono', ui-monospace, Menlo, monospace;
  font-size: 14px; font-weight: 800; flex-shrink: 0;
  color: #1E40AF;
  letter-spacing: 0.3px;
}

/* 询价人 */
.qc-cust {
  font-size: 13px; font-weight: 600;
  color: #1F2D3D;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  min-width: 0;
}
.qc-cust.is-empty { color: #B4BBC4; font-style: italic; font-weight: 400; }

/* 状态 pill */
.qc-status {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 10.5px; font-weight: 600;
  padding: 3px 9px; border-radius: 999px;
  white-space: nowrap; flex-shrink: 0;
}
.qc-status-dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; opacity: 0.9; }
.qc-status.amber { background: #FEF3C7; color: #92400E; }
.qc-status.green { background: #DCFCE7; color: #15803D; }
.qc-status.red   { background: #FEE2E2; color: #991B1B; }
.qc-status.gray  { background: #F1F5F9; color: #64748B; }

/* 时间 */
.qc-time {
  font-size: 11px; color: #94A3B8;
  flex-shrink: 0;
  letter-spacing: 0.3px;
}
.num { font-family: 'JetBrains Mono', 'SF Mono', ui-monospace, Menlo, monospace; }

/* 箭头 */
.qc-arrow {
  display: flex; align-items: center; justify-content: center;
  width: 22px; height: 22px; color: #B4BBC4;
  transition: transform 0.2s; flex-shrink: 0;
}
.qc-arrow.open { transform: rotate(180deg); color: #64748B; }

/* ============ 次行 配件简述 ============ */
.qc-sub {
  position: relative; z-index: 1;
  display: flex; align-items: center; gap: 8px;
  padding: 2px 18px 10px 18px;
  font-size: 11.5px;
}
.qc-sub-text {
  display: block !important;
  font-size: 11.5px !important;
  line-height: 1.3;
  padding: 0 !important;       /* 对抗全局 span { padding: 40px 0 } 这种污染 */
  margin: 0 !important;
  color: #8C959F;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  flex: 1; min-width: 0;
}
.qc-sub-text.is-empty { color: #CBD5E1; font-style: italic; }
.qc-sub-text.err { color: #DC2626; font-weight: 500; }
.qc-sub-text.warn { color: #DC2626; font-weight: 500; }
.qc-sub-text.processing {
  color: #3B82F6; font-weight: 500;
  display: inline-flex; align-items: center; gap: 6px;
}
.qc-spinner {
  width: 10px; height: 10px;
  border: 1.5px solid #BFDBFE;
  border-top-color: #3B82F6;
  border-radius: 50%;
  animation: qc-spin 0.8s linear infinite;
  flex-shrink: 0;
}
@keyframes qc-spin { to { transform: rotate(360deg); } }
.qc-sub-count {
  font-size: 10px; font-weight: 600;
  color: #3370FF; background: #EAF0FB;
  padding: 1px 7px; border-radius: 8px; flex-shrink: 0;
}

/* ============ 展开体（JS 控制 height + display 过渡） ============ */
.qc-body {
  position: relative; z-index: 1;
  display: none;    /* 默认收起，彻底不占布局空间 */
  height: 0;
  overflow: hidden;
  background: #FAFBFD;
  border-top: 1px dashed transparent;
  will-change: height;
  transition: height 0.26s cubic-bezier(0.16, 1, 0.3, 1),
              border-top-color 0.2s ease;
}
.qc-body.collapsing {
  transition: height 0.22s cubic-bezier(0.4, 0, 1, 1),
              border-top-color 0.15s ease;
}
.qc.expanded .qc-body { border-top-color: #E6ECF3; }

.qc-body-inner {
  padding: 4px 18px 18px 18px;
  display: flex; flex-direction: column; gap: 12px;
}

/* 区块卡 */
.qc-block {
  background: #FFFFFF;
  border: 1px solid #E6ECF3;
  border-radius: 10px;
  padding: 14px 16px;
}
.qc-block-title {
  display: flex; align-items: center; gap: 8px;
  font-size: 11px; font-weight: 700;
  color: #64748B;
  letter-spacing: 1px; text-transform: uppercase;
  margin-bottom: 12px;
}
.qc-block-num {
  font-family: 'JetBrains Mono', 'SF Mono', ui-monospace, monospace;
  font-size: 10px; font-weight: 700;
  color: #475569;
  background: #F1F5F9;
  padding: 1px 6px; border-radius: 3px;
  letter-spacing: 0;
}
.qc-block-title.err .qc-block-num { background: #FEE2E2; color: #DC2626; }
.qc-block-meta {
  font-family: 'JetBrains Mono', 'SF Mono', ui-monospace, monospace;
  font-size: 10px; font-weight: 500;
  color: #94A3B8; margin-left: auto;
}

/* KV 行 */
.qc-kv-list { display: flex; flex-direction: column; gap: 6px; }
.qc-kv {
  display: grid; grid-template-columns: 56px 1fr;
  gap: 12px; align-items: baseline;
  font-size: 12px; line-height: 1.5;
}
.qc-k { color: #94A3B8; font-size: 11px; letter-spacing: 0.5px; }
.qc-v { color: #1F2D3D; word-break: break-all; }
.mt-sm { margin-top: 10px; }

/* 配件清单 */
.qc-parts { display: flex; flex-direction: column; gap: 4px; }
.qc-part {
  display: flex; align-items: flex-start; gap: 12px;
  padding: 8px 10px;
  border-radius: 6px;
  transition: background 0.12s;
}
.qc-part:hover { background: #FAFBFD; }
.qc-part-num {
  width: 24px; flex-shrink: 0;
  font-family: 'JetBrains Mono', 'SF Mono', ui-monospace, monospace;
  font-size: 11px; font-weight: 700;
  color: #64748B;
  padding-top: 1px;
}
.qc-part-info { flex: 1; min-width: 0; }
.qc-part-name {
  font-size: 13px; font-weight: 600; color: #1F2D3D;
  margin-bottom: 4px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.qc-part-meta {
  display: flex; gap: 10px; flex-wrap: wrap;
  font-size: 11px; color: #8C959F;
}
.qc-part-oe { color: #64748B; }

/* 空态 / 错误 */
.qc-empty {
  font-size: 12px; color: #B4BBC4;
  text-align: center; padding: 14px 0;
}
.qc-error-msg {
  font-size: 12px; color: #DC2626; font-weight: 500;
  padding: 8px 10px;
  background: #FEE2E2; border-radius: 6px;
  border: 1px solid #FECACA;
  line-height: 1.6;
}

/* ============ 按钮组 ============ */
.qc-actions {
  display: flex; gap: 8px; flex-wrap: wrap;
}
.qc-btn {
  font-family: inherit; cursor: pointer;
  border-radius: 6px; font-weight: 500; font-size: 12px;
  padding: 8px 14px;
  transition: all 0.15s;
  border: 1px solid transparent;
  display: inline-flex; align-items: center; gap: 5px;
}
.qc-btn.primary {
  background: #1E40AF; color: #FFFFFF;
}
.qc-btn.primary:hover { background: #1E3A8A; }
.qc-btn.ghost {
  background: #FFFFFF; color: #475569;
  border-color: #E2E8F0;
}
.qc-btn.ghost:hover { background: #F1F5F9; color: #1F2D3D; border-color: #CBD5E1; }
.qc-btn.ghost.danger { color: #DC2626; }
.qc-btn.ghost.danger:hover { background: #FEE2E2; }
</style>
