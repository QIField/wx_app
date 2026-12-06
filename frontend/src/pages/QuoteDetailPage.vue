<script setup>
/** 全屏报价详情页（新开标签页）
 *
 * 路由: /quote-detail/:id —— history 路由，独立于工作台 main window
 * 数据源: GET /api/quote/inquiries/:id
 * 布局: Hero 仪表板 + 侧栏配件清单 + 主内容表格 + 话术 + 发送
 *
 * 视觉 token 自成体系（复用 --c-primary / --f-num 等全局变量，零外部依赖）。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { fetchQuoteInquiry, sendQuoteInquiry, ignoreQuoteInquiry, saveQuoteOverride, fetchQuoteExplosion } from '../api'

const route = useRoute()
const router = useRouter()

const loading = ref(true)
const error = ref('')
const inquiry = ref(null)
const busy = ref(false)

/** 图片预览（与 ChatPanel 共用 el-image-viewer，支持缩放/旋转/左右切换） */
const preview = ref(null) // { urls: [], index: 0 }
function openPreview(url, list) {
  // 去重 + 保持顺序，点击定位在当前那张
  const urls = [...new Set(list.filter(Boolean))]
  const index = urls.indexOf(url)
  if (urls.length) preview.value = { urls, index: Math.max(0, index) }
}

const data = computed(() => inquiry.value || {})
const r = computed(() => {
  const pj = data.value.price_json
  // 后端可能返回 JSON string（SQLite 边界情况），兜底 parse
  if (typeof pj === 'string') { try { return JSON.parse(pj) } catch { return {} } }
  return pj || {}
})
// 兜底逻辑：后端有时会把 car 覆盖成 {}，此时用 inquiry 顶层字段拼凑
const car = computed(() => {
  const c = r.value.car
  if (c && Object.keys(c).length > 0) return c
  // 兜底：顶层 vin 可能有，但 brandName/model 没了
  return { vin: data.value.vin || '', brandName: '', model: '', yearPattern: '', fuel: '', displacement: '' }
})
const items = computed(() => (r.value.pricing || {}).items || [])
const quoteText = computed(() => ((r.value.pricing || {}).text || '').trim())
const pricing = computed(() => r.value.pricing || {})

const finalPriceOverride = ref(null)
const finalPrice = computed(() => {
  if (finalPriceOverride.value != null) return finalPriceOverride.value
  return pricing.value.final_price
})
const itemCount = computed(() => items.value.length)

/** 所有可预览图片（去重，按 items 顺序） */
const allImages = computed(() => {
  const set = new Set()
  for (const it of items.value) {
    const u = it.product?.image
    if (u) set.add(u)
  }
  return [...set]
})
const carLine = computed(() => {
  const c = car.value
  if (!c || !c.brandName) {
    // 连 brandName 都没有 → 显示 part_name 兜底
    return data.value.part_name || '（未识别车型）'
  }
  const head = [c.brandName, c.model].filter(Boolean).join(' ')
  const tail = [c.yearPattern ? `${c.yearPattern}款` : '', c.displacement, c.fuel].filter(Boolean).join(' ')
  return tail ? `${head} ${tail}` : head
})
const vinShort = computed(() => {
  const v = car.value.vin || data.value.vin
  if (!v) return ''
  return v.length > 8 ? '···' + v.slice(-8) : v
})

/** 询价单号：Q-MMDD-DDDD（后端 daily_seq = 当天创建序号，不是全局 id）。 */
const inquiryNo = computed(() => {
  const id = data.value.id
  if (!id) return ''
  const ca = data.value.created_at || ''
  const mmdd = ca.length >= 10 ? ca.slice(5, 10).replace('-', '') : ''
  const seq = data.value.daily_seq || id
  return mmdd ? `Q-${mmdd}-${String(seq).padStart(4, '0')}` : `Q-${String(seq).padStart(4, '0')}`
})

async function load(id) {
  loading.value = true; error.value = ''
  try {
    inquiry.value = await fetchQuoteInquiry(id)
    finalPriceOverride.value = null // 新询价重置本地 override
  } catch (e) { error.value = e.message || '加载失败' }
  finally { loading.value = false }
}

/** 判断 item 是否有有效产品数据（后端找不到产品时会把 product_name 设成字面量 "找不到产品"） */
function hasValidProduct(it) {
  const p = it?.product
  if (!p) return false
  // 后端特殊标记
  if (p.product_name === '找不到产品') return false
  // 有真实产品名 或 有产品图 → 有效
  if ((p.product_name || '').trim() || p.image) return true
  // child 里有任一品牌有 product_id 或有效价格 → 有效
  return (p.child || []).some(c =>
    c.product_id || c.cost_price || c.retail_price || c.store_price
  )
}

/** 获取产品显示名：优先 product.product_name，其次 it.part（但 part===oe 时视为无效）；都没有就返回空串（不兜底破折号） */
function getProductName(it) {
  const pn = it?.product?.product_name
  if (pn && pn !== '找不到产品') return pn
  if (it?.part && it.part !== it?.oe) return it.part
  return ''
}

const inquiryId = computed(() => Number(route.params.id) || 0)
onMounted(() => { if (inquiryId.value) load(inquiryId.value) })
watch(inquiryId, (v) => { if (v) load(v) })

function goBack() {
  // 优先回工作台，如果没有历史就新开一个
  if (history.length > 1) router.back()
  else window.open('/', '_blank')
}

/* ---------- 动作 ---------- */
async function onSend() {
  busy.value = true
  try {
    await sendQuoteInquiry(data.value.id)
    ElMessage.success('报价已发送')
    await load(data.value.id)
  } catch (e) { ElMessage.error(e.message || '发送失败') }
  finally { busy.value = false }
}
async function onIgnore() {
  busy.value = true
  try {
    await ignoreQuoteInquiry(data.value.id)
    ElMessage.success('已忽略')
    await load(data.value.id)
  } catch (e) { ElMessage.error(e.message || '操作失败') }
  finally { busy.value = false }
}
async function copyText() {
  try { await navigator.clipboard.writeText(quoteText.value); ElMessage.success('话术已复制') }
  catch { ElMessage.error('复制失败') }
}

/* ---------- 行内改价 debounce 自动保存 ---------- */
const saveState = ref('') // '' | 'dirty' | 'saving' | 'saved' | 'error'
let debounceTimer = null

function updateItemPrice(it, val) {
  const n = Number(val)
  if (Number.isNaN(n) || n <= 0) return
  it.final_price = n
  saveState.value = 'dirty'
  // debounce 800ms 自动保存
  clearTimeout(debounceTimer)
  debounceTimer = setTimeout(saveAllOverrides, 800)
}

async function saveAllOverrides() {
  if (saveState.value === 'saving' || saveState.value === 'saved') return
  const dirty = items.value.filter((it) => {
    const original = pricing.value.items?.find?.((x) => x.oe === it.oe)
    return String(it.final_price) !== String(original?.final_price)
  })
  if (!dirty.length) { saveState.value = ''; return }
  saveState.value = 'saving'
  try {
    await saveQuoteOverride(data.value.id, dirty.map((it) => ({
      oe: it.oe, final_price: Number(it.final_price).toFixed(2),
    })))
    saveState.value = 'saved'
    // 汇总卡 final_price 本地联动刷新（用 override ref，不直接改 pricing computed）
    const newTotal = items.value.reduce((s, i) => s + Number(i.final_price || 0), 0).toFixed(2)
    finalPriceOverride.value = newTotal
    // 2s 后清 saved 提示
    setTimeout(() => { if (saveState.value === 'saved') saveState.value = '' }, 2000)
  } catch (e) {
    saveState.value = 'error'
    ElMessage.error('改价保存失败：' + (e.message || e))
  }
}

/* ---------- 手动报价（manual quotes）---------- */
// 从后端 override_pricing.manual_quotes 加载已有手动报价
const existingManualQuotes = computed(() => {
  const ov = inquiry.value?.override_pricing || {}
  return ov.manual_quotes || {}
})

// 本地可编辑的手动报价：{ [oe]: [{ brand_name, price, remark, oe, _local_id }] }
// _local_id 用于前端 key，防止添加新行时 Vue 复用错误
const localManualQuotes = ref({})

// 初始化 watch：只在 mount 时从服务器加载一次，之后由前端维护，避免并发保存时旧响应复活已删除项
let mqInitialized = false
watch(existingManualQuotes, (val) => {
  if (mqInitialized) return  // 后续服务器返回的旧值不再覆盖本地
  // 深拷贝 + 添加 _local_id
  const next = {}
  for (const [oe, list] of Object.entries(val)) {
    next[oe] = list.map((q, i) => ({ ...q, _local_id: `mq-${oe}-${i}` }))
  }
  localManualQuotes.value = next
  mqInitialized = true
}, { immediate: true })

// 正在编辑的手动报价表单状态：{ [oe]: { editing: bool, form: {...} } }
const mqEditing = ref({})

function startAddManualQuote(oe) {
  mqEditing.value[oe] = {
    editing: true,
    form: { brand_name: '', price: '', remark: '', oe: '' }
  }
}

function cancelAddManualQuote(oe) {
  delete mqEditing.value[oe]
}

function addManualQuote(oe) {
  const form = mqEditing.value[oe]?.form
  if (!form) return
  // 至少要有品牌或价格
  if (!form.brand_name?.trim() && !form.price) {
    ElMessage.warning('请填写品牌或价格')
    return
  }
  // 校验价格
  let priceNum = ''
  if (form.price) {
    const n = Number(form.price)
    if (Number.isNaN(n) || n < 0) {
      ElMessage.warning('价格无效')
      return
    }
    priceNum = n > 0 ? n.toFixed(2) : ''
  }
  const newQuote = {
    brand_name: form.brand_name?.trim() || '',
    price: priceNum,
    remark: form.remark?.trim() || '',
    oe: form.oe?.trim() || '',
    _local_id: `mq-new-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
  }
  // 添加到 localManualQuotes
  if (!localManualQuotes.value[oe]) localManualQuotes.value[oe] = []
  localManualQuotes.value[oe] = [...localManualQuotes.value[oe], newQuote]
  // 清空表单但保持编辑状态（方便继续添加）
  mqEditing.value[oe].form = { brand_name: '', price: '', remark: '', oe: '' }
  // 触发保存
  saveManualQuotes()
}

function removeManualQuote(oe, localId) {
  const list = localManualQuotes.value[oe]
  if (!list) return
  // 先改本地（即时响应）
  const next = list.filter(q => q._local_id !== localId)
  if (next.length === 0) {
    const copy = { ...localManualQuotes.value }
    delete copy[oe]
    localManualQuotes.value = copy
  } else {
    localManualQuotes.value = { ...localManualQuotes.value, [oe]: next }
  }
  // 触发保存
  saveManualQuotes()
}

// 按价格排序的手动报价列表（用于展示）
function sortedManualQuotes(oe) {
  const list = localManualQuotes.value[oe] || []
  return [...list].sort((a, b) => {
    const ap = Number(a.price || 0)
    const bp = Number(b.price || 0)
    // 有价格的在前，升序；无价格的放最后
    if (ap <= 0 && bp > 0) return 1
    if (ap > 0 && bp <= 0) return -1
    return ap - bp
  })
}

// debounce 保存手动报价 + 请求序号防竞态
let mqSaveTimer = null
let mqSaveSeq = 0  // 每次发送请求递增，只接受最新序号的响应
function saveManualQuotes() {
  clearTimeout(mqSaveTimer)
  mqSaveTimer = setTimeout(() => {
    // 构造 payload（去掉 _local_id）——只用当前本地状态，不从服务器旧值合，避免竞态污染
    const payload = {}
    for (const [oe, list] of Object.entries(localManualQuotes.value)) {
      const cleaned = list.map(({ _local_id, ...rest }) => rest)
        .filter(q => q.brand_name || q.price)
      if (cleaned.length) payload[oe] = cleaned
    }

    // 保留服务器已有的 child_overrides / items（其他模块的改价），只替换 manual_quotes
    const existing = inquiry.value?.override_pricing || {}
    const body = {}
    if (existing.child_overrides?.length) body.child_overrides = existing.child_overrides
    if (existing.items?.length) body.items = existing.items
    body.manual_quotes = payload  // 空 dict {} 也必须发——告诉后端"用户清空了"

    // 递增请求序号，标记这是最新请求
    const thisSeq = ++mqSaveSeq

    saveQuoteOverride(data.value.id, body).then((resp) => {
      // 竞态防护：如果不是最新请求的响应，直接丢弃
      if (thisSeq !== mqSaveSeq) return
      if (resp) {
        // 话术模板从服务器返回的 price_json 读（权威值）
        inquiry.value = { ...inquiry.value, price_json: resp.price_json || inquiry.value.price_json }
        // override_pricing 也从服务器读（但不再反向同步 localManualQuotes）
        if (resp.override_pricing) {
          inquiry.value = { ...inquiry.value, override_pricing: resp.override_pricing }
        }
      }
    }).catch((e) => {
      if (thisSeq !== mqSaveSeq) return  // 过期失败也忽略
      // 最后兜底：话术没刷新就重新拉一次详情
      console.warn('手动报价保存失败，尝试重新加载：', e.message || e)
      fetchQuoteInquiry(data.value.id).then((fresh) => {
        if (fresh) {
          inquiry.value = fresh
          mqInitialized = false  // 允许 watch 重新从服务器同步一次（最终兜底）
        }
      }).catch(() => {
        ElMessage.error('手动报价保存失败：' + (e.message || e))
      })
    })
  }, 600)  // 600ms debounce
}

/* ---------- 开思价（retail_price）改价 debounce ---------- */
let retailDebounce = null

function onRetailEdit(it, c) {
  // 校验
  const n = Number(c.retail_price)
  if (Number.isNaN(n) || n <= 0) {
    // 无效 → 恢复原值
    const orig = pricing.value.items?.find?.((x) => x.oe === it.oe)
        ?.product?.child?.find?.((ch) => ch.brand_name === c.brand_name)
    c.retail_price = orig?.retail_price || ''
    ElMessage.warning('价格无效，已恢复')
    return
  }
  // 重算 sell_price（我方报价）
  const r = Number(pricing.value.rate || 1)
  c.sell_price = (n * r).toFixed(2)
  c.sell_price_fmt = `¥${Math.round(n * r)}`
  saveState.value = 'dirty'
  clearTimeout(retailDebounce)
  retailDebounce = setTimeout(() => saveRetailOverride(it, c, n), 800)
}

async function saveRetailOverride(it, c, newRetail) {
  saveState.value = 'saving'
  try {
    // 同时算顶层 item.final_price（取该 item 首个有 sell_price 的 child）
    let firstSell = null
    for (const ch of (it.product?.child || [])) {
      const s = Number(ch.sell_price || 0)
      if (s > 0) { firstSell = s; break }
    }
    const resp = await saveQuoteOverride(data.value.id, {
      child_overrides: [{
        oe: it.oe,
        brand_name: c.brand_name,
        retail_price: Number(newRetail).toFixed(2),
      }],
      items: firstSell ? [{ oe: it.oe, final_price: firstSell.toFixed(2) }] : [],
    })
    // 后端返回的就是完整 inquiry（axios 拦截器已拆 {code,msg,data} → 直接给 data）
    // 所以 resp 本身就是 inquiry 对象，没有 resp.data 层
    const serverPj = resp?.price_json
    if (serverPj) {
      inquiry.value = { ...inquiry.value, price_json: serverPj }
    }
    saveState.value = 'saved'
    setTimeout(() => { if (saveState.value === 'saved') saveState.value = '' }, 2000)
  } catch (e) {
    saveState.value = 'error'
    ElMessage.error('改价保存失败：' + (e.message || e))
  }
}

/* ---------- 左侧列表 ↔ 右侧表格联动 ---------- */
const activeItemIndex = ref(0)

async function scrollToRow(i) {
  activeItemIndex.value = i
  await nextTick()
  const el = document.getElementById(`row-${i}`)
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    // 短暂高亮闪烁提示
    el.classList.add('row-flash')
    setTimeout(() => el.classList.remove('row-flash'), 1200)
  }
}

function onSidebarClick(i) {
  scrollToRow(i)
}

/* ---------- 爆炸图弹窗 ---------- */
const explosionVisible = ref(false)
const explosionLoading = ref(false)
const explosionItem = ref(null) // { part, oe }
const explosionList = ref([])   // partImagesList
const explosionError = ref('')

// 爆炸图服务 CDN 前缀（partImages 返回的 x_img_url 是相对路径 /static/imgfile/xxx.png）
const EXPLOSION_CDN = 'http://wx_api.fsbbr.net'

function explosionImageUrl(row) {
  const u = row?.x_img_url || row?.images_position || ''
  if (!u) return ''
  if (u.startsWith('http')) return u
  return EXPLOSION_CDN + u
}

async function openExplosion(it) {
  if (!it?.oe) { ElMessage.warning('该配件无 OE 号'); return }
  explosionItem.value = { part: getProductName(it), oe: it.oe }
  explosionList.value = []
  explosionError.value = ''
  explosionVisible.value = true
  explosionLoading.value = true
  try {
    const resp = await fetchQuoteExplosion(inquiryId.value, it.oe)
    explosionList.value = resp?.partImagesList || []
    if (!explosionList.value.length) {
      explosionError.value = '暂无爆炸图数据（上游服务可能暂不可用）'
    }
  } catch (e) {
    explosionError.value = e.message || '加载失败'
  } finally {
    explosionLoading.value = false
  }
}
</script>

<template>
  <div class="qd">
    <!-- ===== 顶部栏 ===== -->
    <header class="topbar">
      <div class="tb-left">
        <button class="tb-back" @click="goBack">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M15 18l-6-6 6-6"/>
          </svg>
          返回工作台
        </button>
        <div class="tb-breadcrumb">
          <span>报价管理</span><span class="sep">/</span>
          <span>询价单 #{{ data.id }}</span><span class="sep">/</span>
          <span class="cur">报价详情</span>
        </div>
      </div>
    </header>

    <!-- ===== 加载态 / 错误 ===== -->
    <div v-if="loading" class="loading">
      <div class="spinner"></div> 加载报价详情中...
    </div>
    <div v-else-if="error" class="loading err">
      ❌ {{ error }}
    </div>

    <main v-else class="main">

      <!-- ===== HERO 仪表板：车型 + VIN + 询价人 + 状态 ===== -->
      <section class="hero">
        <div class="hero-row">
          <div class="hero-main">
            <div class="hero-title-row">
              <div class="hero-title">{{ carLine }}</div>
              <span class="hero-inq-no num" v-if="inquiryNo">{{ inquiryNo }}</span>
            </div>
            <div class="hero-meta">
              <span class="hm-item"><b>VIN</b> <span class="num">{{ data.vin }}</span></span>
              <span class="hm-item"><b>询价人</b> {{ data.conversation_name || data.sender_name }}</span>
            </div>
          </div>
          <div class="hero-status" :class="'hs-' + data.status">
            <div class="hs-dot"></div>
            <div class="hs-label">{{ data.status_label }}</div>
          </div>
        </div>
      </section>

      <!-- ===== 双栏：侧栏配件清单 + 主内容 ===== -->
      <div class="grid">
        <!-- 侧栏：配件清单 -->
        <aside class="sidebar">
          <div class="sb-head">
            <div class="sb-title">询价配件清单</div>
            <div class="sb-count">{{ itemCount }} 项</div>
          </div>
          <div class="sb-list">
            <div
              v-for="(it, i) in items" :key="i"
              class="sb-item"
              :class="{ active: i === activeItemIndex }"
              @click="onSidebarClick(i)"
            >
              <div class="sb-idx">{{ (i + 1).toString().padStart(2, '0') }}</div>
              <img v-if="it.product?.image" class="sb-img" :src="it.product.image" @click.stop="openPreview(it.product.image, allImages)">
              <div v-else class="sb-img ph">图</div>
              <div class="sb-info">
                <div class="sb-name" :title="getProductName(it)">{{ getProductName(it) }}</div>
                <div class="sb-oe num">OE {{ it.oe }}</div>
                <div class="sb-bottom">
                  <span class="sb-brand">{{ it.product?.brand_name }}</span>
                </div>
              </div>
              <!-- 爆炸图按钮（右上角） -->
              <button
                class="sb-expl-btn"
                title="查看爆炸图"
                @click.stop="openExplosion(it)"
              >
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                  <rect x="3" y="4" width="16" height="14" rx="2"/>
                  <circle cx="8.5" cy="9.5" r="1.5"/>
                  <path d="M21 16l-4-4-7 7"/>
                  <path d="M14 3v2M17 2l-1 1.5M11 3l1 2"/>
                </svg>
              </button>
            </div>
          </div>
        </aside>

        <!-- 主内容 -->
        <section class="main-col">
          <!-- 图片列表格 -->
          <div class="panel">
            <div class="panel-head">
              <div class="panel-title">
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 3h18v18H3z"/><path d="M3 9h18M9 21V9"/></svg>
                报价明细
                <span class="panel-tag">{{ itemCount }} 款</span>
              </div>
              <div class="panel-actions">
                <!-- 保存状态指示器：改价 debounce 自动保存 -->
                <span class="save-indicator" :class="'si-' + saveState" v-if="saveState">
                  <svg v-if="saveState === 'saving'" class="spin" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2">
                    <path d="M21 12a9 9 0 1 1-6.219-8.56"/>
                  </svg>
                  <span v-else-if="saveState === 'saved'">✓ 已保存</span>
                  <span v-else-if="saveState === 'dirty'">⏱ 待保存…</span>
                  <span v-else-if="saveState === 'error'">✗ 保存失败</span>
                </span>
                <button class="btn btn-sm btn-ghost" @click="copyText" v-if="quoteText">复制所有报价</button>
              </div>
            </div>
            <!-- 商品卡片列表 -->
            <div class="cards">
              <article
                v-for="(it, i) in items" :key="i"
                :id="'row-' + i"
                class="pcard"
                :class="{ active: i === activeItemIndex }"
              >
                <!-- 左侧竖线装饰 -->
                <div class="pcard-accent"></div>
                <!-- 右侧：编号徽章 -->
                <div class="pcard-badge">#{{ (i+1).toString().padStart(2,'0') }}</div>

                <!-- 内容 -->
                <div class="pcard-body">
                  <!-- === 头部：OE号+产品名，右侧4S售价 === -->
                  <div class="pcard-head">
                    <div class="pcard-title-wrap">
                      <span class="pcard-oe-num num" v-if="it.oe">{{ it.oe }}</span>
                      <span class="pcard-oe-sep" v-if="it.oe && hasValidProduct(it) && getProductName(it)">·</span>
                      <span class="pcard-product-name" v-if="hasValidProduct(it) && getProductName(it)">{{ getProductName(it) }}</span>
                      <span class="pcard-not-found" v-else-if="!hasValidProduct(it)">找不到产品</span>
                    </div>
                    <div class="pcard-price">
                      <span class="pp-label num">4S销售价</span>
                      <span class="pp-value num">¥{{ it.product?.store_price || it.sale_price || '—' }}</span>
                    </div>
                  </div>

                  <!-- === 品牌详情表格（有有效产品数据时才显示） === -->
                  <div class="pcard-detail">
                    <div class="pd-table" v-if="hasValidProduct(it) && it.product?.child?.length">
                      <!-- 表头 -->
                      <div class="pd-table-head">
                        <div class="pd-col pd-col-brand">渠道品牌</div>
                        <div class="pd-col pd-col-cost">成本价</div>
                        <div class="pd-col pd-col-retail">开票价</div>
                        <div class="pd-col pd-col-stock">库存</div>
                      </div>
                      <!-- 每个品牌一行 -->
                      <div v-for="(c, ci) in (it.product?.child || [])" :key="ci" class="pd-table-row">
                        <div class="pd-col pd-col-brand">
                          <span v-if="c.oe" class="pd-brand-oe num">{{ c.oe }}</span>
                          <span class="pd-brand-name" :class="{
                            red: (c.brand_name || '').includes('原厂'),
                            orange: (c.brand_name || '').includes('马勒')
                          }">{{ c.brand_name || `渠道${ci+1}` }}</span>
                          <span v-if="c.quote_product_remark" class="pd-spec-tag">{{ c.quote_product_remark }}</span>
                        </div>
                        <div class="pd-col pd-col-cost num">{{ c.cost_price || '—' }}</div>
                        <div class="pd-col pd-col-retail pd-col-editable">
                          <input
                            class="pd-stat-input num"
                            type="number"
                            min="0"
                            step="0.01"
                            v-model.number="c.retail_price"
                            @blur="onRetailEdit(it, c)"
                            @keyup.enter="$event.target.blur()"
                          />
                        </div>
                        <div class="pd-col pd-col-stock num">{{ c.stock != null ? c.stock : '—' }}</div>
                      </div>
                    </div>

                    <!-- 找不到产品时显示提示 -->
                    <div class="pd-not-found" v-else-if="!hasValidProduct(it)">
                      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/><path d="M11 8v6"/><path d="M8 11h6"/></svg>
                      找不到产品
                    </div>

                    <!-- 手动报价区 -->
                    <div class="pd-manual">
                      <div class="pd-manual-head">
                        <span class="pd-manual-title">
                          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>
                          手动报价
                        </span>
                        <button
                          class="pd-manual-add"
                          @click="startAddManualQuote(it.oe)"
                          v-if="!mqEditing[it.oe]?.editing"
                        >+ 添加</button>
                      </div>

                      <!-- 已添加的手动报价列表（按价格排序） -->
                      <div class="pd-mq-list" v-if="sortedManualQuotes(it.oe).length">
                        <div
                          v-for="mq in sortedManualQuotes(it.oe)"
                          :key="mq._local_id"
                          class="pd-mq-item"
                        >
                          <div class="pd-mq-content">
                            <span class="pd-mq-brand">{{ mq.brand_name || '—' }}</span>
                            <span v-if="mq.price" class="pd-mq-price num">¥{{ Number(mq.price).toFixed(0) }}</span>
                            <span v-if="mq.remark" class="pd-mq-remark">{{ mq.remark }}</span>
                            <span v-if="mq.oe" class="pd-mq-oe num">OE {{ mq.oe }}</span>
                          </div>
                          <button class="pd-mq-del" @click="removeManualQuote(it.oe, mq._local_id)" title="删除">
                            <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                          </button>
                        </div>
                      </div>

                      <!-- 添加表单 -->
                      <div class="pd-mq-form" v-if="mqEditing[it.oe]?.editing">
                        <div class="pd-mq-row">
                          <input
                            class="pd-mq-input"
                            type="text"
                            placeholder="品牌（必填）"
                            v-model="mqEditing[it.oe].form.brand_name"
                            @keyup.enter="addManualQuote(it.oe)"
                          />
                          <input
                            class="pd-mq-input num"
                            type="number"
                            min="0"
                            step="0.01"
                            placeholder="价格"
                            v-model="mqEditing[it.oe].form.price"
                            @keyup.enter="addManualQuote(it.oe)"
                          />
                        </div>
                        <div class="pd-mq-row">
                          <input
                            class="pd-mq-input"
                            type="text"
                            placeholder="备注（选填）"
                            v-model="mqEditing[it.oe].form.remark"
                            @keyup.enter="addManualQuote(it.oe)"
                          />
                          <input
                            class="pd-mq-input"
                            type="text"
                            placeholder="OE（选填）"
                            v-model="mqEditing[it.oe].form.oe"
                            @keyup.enter="addManualQuote(it.oe)"
                          />
                        </div>
                        <div class="pd-mq-actions">
                          <button class="pd-mq-btn-ok" @click="addManualQuote(it.oe)">添加</button>
                          <button class="pd-mq-btn-cancel" @click="cancelAddManualQuote(it.oe)">取消</button>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </article>
            </div>
          </div>
        </section>

        <!-- 右栏：话术模板 + 发送按钮 -->
        <aside class="quote-col">
          <!-- 报价话术 -->
          <div class="panel" v-if="quoteText">
            <div class="panel-head">
              <div class="panel-title">
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                AI 生成报价话术
              </div>
              <div class="panel-actions">
                <button class="btn btn-sm btn-ghost" @click="copyText">复制话术</button>
              </div>
            </div>
            <pre class="quote-text">{{ quoteText }}</pre>
          </div>

          <!-- 人工处理（始终可操作：已发送的也可重新发送） -->
          <div class="panel send-panel">
            <div class="panel-head">
              <div class="panel-title">
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>
                人工处理
              </div>
              <span v-if="data.sent_at" class="sent-hint">
                <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
                已于 {{ data.sent_at }} 发送 · 可重新发送
              </span>
            </div>
            <div class="send-row">
              <button class="btn btn-ignore" :disabled="busy || data.status === 3" @click="onIgnore">
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>
                忽略此询价
              </button>
              <button class="btn btn-send" :disabled="busy" @click="onSend">
                <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M22 2 11 13"/><path d="M22 2l-7 20-4-9-9-4 20-7z"/>
                </svg>
                {{ data.status === 3 ? '重新发送报价' : '发送报价' }}
              </button>
            </div>
          </div>
        </aside>
      </div>
    </main>

    <!-- ===== 爆炸图弹窗 ===== -->
    <el-dialog
      v-model="explosionVisible"
      width="820px"
      :close-on-click-modal="true"
      class="explosion-dialog"
      destroy-on-close
    >
      <template #header>
        <div class="expl-header">
          <span class="expl-title">爆炸图 · {{ explosionItem?.part || '—' }}</span>
          <span class="expl-oe" v-if="explosionItem?.oe">OE {{ explosionItem.oe }}</span>
        </div>
      </template>

      <div class="expl-body">
        <!-- 加载态 -->
        <div v-if="explosionLoading" class="expl-loading">
          <div class="spinner"></div> 加载爆炸图中...
        </div>

        <!-- 错误/空态 -->
        <div v-else-if="explosionError" class="expl-empty">
          <div class="expl-empty-icon">⚠️</div>
          <div class="expl-empty-text">{{ explosionError }}</div>
        </div>

        <!-- 正常态：左清单 + 右图 -->
        <template v-else>
          <!-- 左：配件清单 -->
          <div class="expl-list">
            <div class="expl-list-title">配件清单（{{ explosionList.length }}）</div>
            <div class="expl-list-scroll">
              <div v-for="(row, idx) in explosionList" :key="idx" class="expl-list-item">
                <span class="expl-label">{{ row.imageLabel || (idx + 1) }}</span>
                <div class="expl-item-info">
                  <div class="expl-item-name">{{ row.oeName || row.stdName || '—' }}</div>
                  <div class="expl-item-sub">
                    <span>零件号: {{ row.oeCodeTrim || row.oeCode || '—' }}</span>
                    <span class="expl-item-price">4S ¥{{ row.price4s || '—' }}</span>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 右：爆炸图 -->
          <div class="expl-image-wrap">
            <img
              v-if="explosionList[0]?.x_img_url"
              :src="explosionImageUrl(explosionList[0])"
              class="expl-image"
              alt="爆炸图"
            />
            <div v-else class="expl-no-img">
              <div class="expl-no-img-icon">🔍</div>
              <div>暂无爆炸图</div>
            </div>
          </div>
        </template>
      </div>

      <template #footer>
        <div class="expl-footer-tip">爆炸图由快捷报价服务提供</div>
      </template>
    </el-dialog>

    <!-- 图片全屏预览（与 ChatPanel 共用 el-image-viewer，支持缩放/旋转/键盘方向键切换） -->
    <el-image-viewer
      v-if="preview"
      :url-list="preview.urls"
      :initial-index="preview.index"
      hide-on-click-modal
      @close="preview = null"
    />
  </div>
</template>

<style scoped>
/* ===== 全局 token ===== */
.qd {
  --c-primary: #E82016;
  --c-primary-deep: #C31A0E;
  --c-primary-soft: #FDEBEA;
  --c-primary-glow: rgba(232,32,22,0.18);
  --c-navy-900: #050B1A;
  --c-navy-800: #0E1C3D;
  --c-navy-700: #1A2E58;
  --c-navy-600: #2A4680;
  --c-bg: #F4F6FA;
  --c-surface: #FFFFFF;
  --c-panel: #FAFBFD;
  --c-text: #1F2D3D;
  --c-text-sub: #64748B;
  --c-text-muted: #94A3B8;
  --c-border: #E6ECF3;
  --c-border-strong: #CBD5E1;
  --c-danger: #DC2626;
  --f-num: 'JetBrains Mono', 'SF Mono', ui-monospace, Menlo, monospace;

  min-height: 100vh;
  background: var(--c-bg);
  font-family: 'PingFang SC', -apple-system, BlinkMacSystemFont, sans-serif;
  color: var(--c-text);
}

/* ===== 顶部栏 ===== */
.topbar {
  position: sticky; top: 0; z-index: 100;
  display: flex; justify-content: space-between; align-items: center;
  height: 48px; padding: 0 22px;
  background: var(--c-navy-800);
  color: #fff;
  box-shadow: 0 1px 4px rgba(14,28,61,0.15);
}
.tb-left { display: flex; align-items: center; gap: 14px; }
.tb-back {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 12px; color: rgba(255,255,255,0.9);
  padding: 4px 12px; border-radius: 6px;
  border: 1px solid rgba(255,255,255,0.2); background: rgba(255,255,255,0.06);
  cursor: pointer; transition: all 0.15s;
}
.tb-back:hover { background: rgba(255,255,255,0.15); border-color: rgba(255,255,255,0.45); }
.tb-breadcrumb { font-size: 12px; opacity: 0.75; display: flex; align-items: center; gap: 6px; }
.tb-breadcrumb .sep { opacity: 0.35; }
.tb-breadcrumb .cur { opacity: 1; font-weight: 500; }

/* ===== 加载态 ===== */
.loading {
  display: grid; place-items: center; gap: 12px;
  padding: 80px 20px; text-align: center;
  color: var(--c-text-sub); font-size: 14px;
}
.loading.err { color: var(--c-danger); }
.spinner {
  width: 24px; height: 24px; border-radius: 50%;
  border: 2.5px solid var(--c-border); border-top-color: var(--c-primary);
  animation: spin 0.8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

/* ===== 主布局 ===== */
.main {
  max-width: 1800px; margin: 0 auto;
  padding: 22px 28px 60px;
  display: flex; flex-direction: column; gap: 20px;
}

/* ===== HERO 仪表板（精简版：车型 + VIN + 询价人 + 状态）===== */
.hero {
  background: linear-gradient(135deg, var(--c-navy-800) 0%, var(--c-navy-700) 100%);
  border-radius: 12px;
  padding: 18px 24px;
  position: relative; overflow: hidden;
  box-shadow: 0 4px 18px rgba(14,28,61,0.14);
  color: #fff;
}
/* 装饰光圈（缩小） */
.hero::before {
  content: ''; position: absolute;
  top: -40px; right: -40px;
  width: 180px; height: 180px; border-radius: 50%;
  background: radial-gradient(circle, rgba(255,255,255,0.1) 0%, transparent 70%);
  pointer-events: none;
}
.hero-row {
  position: relative; z-index: 1;
  display: flex; align-items: center; justify-content: space-between;
  gap: 16px;
}
.hero-main { min-width: 0; flex: 1; }
.hero-title-row {
  display: flex; align-items: center; gap: 12px;
  margin-bottom: 6px;
}
.hero-title {
  font-size: 18px; font-weight: 600;
  letter-spacing: 0.3px;
}
.hero-inq-no {
  font-size: 12px; font-weight: 500;
  padding: 3px 10px; border-radius: 4px;
  background: rgba(255,255,255,0.12);
  border: 1px solid rgba(255,255,255,0.22);
  letter-spacing: 0.5px;
  opacity: 0.95;
}
.hero-meta {
  display: flex; gap: 18px; flex-wrap: wrap;
  font-size: 12px; opacity: 0.75;
}
.hm-item b { font-weight: 500; opacity: 0.5; margin-right: 4px; }

/* 状态徽章（保留，颜色逻辑不变） */
.hero-status {
  display: flex; align-items: center; gap: 6px;
  padding: 5px 12px; border-radius: 999px;
  font-size: 12px; font-weight: 600;
  background: rgba(255,255,255,0.08);
  border: 1px solid rgba(255,255,255,0.18);
  flex-shrink: 0;
}
.hs-dot {
  width: 7px; height: 7px; border-radius: 50%;
  background: #E2E8F0;
}
.hero-status.hs-0, .hero-status.hs-1 { background: #FEF3C7; color: #92400E; border-color: #FDE68A; }
.hero-status.hs-0 .hs-dot, .hero-status.hs-1 .hs-dot { background: #F59E0B; }
.hero-status.hs-3 { background: #DCFCE7; color: #15803D; border-color: #BBF7D0; }
.hero-status.hs-3 .hs-dot { background: #22C55E; box-shadow: 0 0 8px #22C55E; }
.hero-status.hs-4 { background: #F1F5F9; color: #64748B; border-color: #E2E8F0; }
.hero-status.hs-2 { background: #FEE2E2; color: #991B1B; border-color: #FECACA; }

/* ===== 三栏布局 ===== */
.grid {
  display: grid;
  grid-template-columns: 300px 1fr 400px;
  gap: 24px;
  align-items: start;
}

/* ===== 右侧话术栏 ===== */
.quote-col {
  display: flex; flex-direction: column; gap: 14px;
  position: sticky; top: 66px;
  max-height: calc(100vh - 82px);
  overflow-y: auto;
}

/* ===== 侧栏 ===== */
.sidebar {
  background: var(--c-surface);
  border: 1px solid var(--c-border);
  border-radius: 12px;
  overflow: hidden;
  box-shadow: 0 1px 3px rgba(14,28,61,0.05);
  position: sticky; top: 66px;
  max-height: calc(100vh - 82px);
  display: flex; flex-direction: column;
}
.sb-head {
  padding: 14px 18px;
  border-bottom: 1px solid var(--c-border);
  display: flex; justify-content: space-between; align-items: center;
}
.sb-title {
  font-size: 12px; font-weight: 700;
  letter-spacing: 0.5px; text-transform: uppercase;
  color: var(--c-text);
}
.sb-count {
  font-size: 11px; font-family: var(--f-num);
  color: var(--c-text-muted);
  padding: 2px 8px; border-radius: 4px;
  background: var(--c-bg); border: 1px solid var(--c-border);
}
.sb-list { padding: 6px; display: flex; flex-direction: column; gap: 2px; overflow-y: auto; }

.sb-item {
  position: relative;
  display: flex; gap: 8px; padding: 8px 8px 8px 6px;
  border-radius: 8px;
  border: 1px solid transparent;
  cursor: pointer;
  transition: all 0.15s;
  align-items: center;
}
.sb-item:hover { border-color: var(--c-border-strong); background: var(--c-panel); }
.sb-item.active {
  border-color: var(--c-primary);
  background: var(--c-primary-soft);
  box-shadow: 0 0 0 2px rgba(232,32,22,0.1);
}
.sb-idx {
  width: 22px; height: 22px; flex-shrink: 0;
  display: grid; place-items: center;
  font-family: var(--f-num); font-size: 10px; font-weight: 700;
  color: var(--c-text-muted);
  background: var(--c-bg);
  border-radius: 4px;
  transition: all 0.15s;
}
.sb-item.active .sb-idx {
  background: var(--c-primary);
  color: #fff;
}
.sb-img {
  width: 44px; height: 44px; flex-shrink: 0;
  object-fit: cover; border-radius: 6px;
  border: 1px solid var(--c-border); cursor: zoom-in;
  background: var(--c-bg);
}
.sb-img.ph { display: grid; place-items: center; font-size: 10px; color: var(--c-text-muted); }
.sb-info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.sb-name { font-size: 12px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sb-oe { font-size: 10px; color: var(--c-text-muted); }
.sb-bottom { display: flex; justify-content: space-between; align-items: center; margin-top: 2px; }
.sb-brand { font-size: 10px; color: var(--c-text-sub); }
.sb-price { font-size: 12px; font-weight: 700; color: var(--c-primary); }

.sb-expl-btn {
  position: absolute; right: 6px; top: 6px;
  width: 26px; height: 22px;
  display: flex; align-items: center; justify-content: center;
  border: 1px solid var(--c-border-strong);
  background: var(--c-surface);
  border-radius: 5px;
  color: var(--c-text-sub);
  cursor: pointer;
  transition: all 0.15s;
  z-index: 2;
}
.sb-expl-btn:hover {
  background: var(--c-primary);
  border-color: var(--c-primary);
  color: #fff;
  transform: scale(1.06);
}


/* ===== 主内容 ===== */
.main-col { display: flex; flex-direction: column; gap: 18px; min-width: 0; }

/* Panel（统一替代 section） */
.panel {
  background: var(--c-surface);
  border: 1px solid var(--c-border);
  border-radius: 12px;
  box-shadow: 0 1px 3px rgba(14,28,61,0.05);
  overflow: hidden;
}
.panel-head {
  display: flex; justify-content: space-between; align-items: center;
  padding: 13px 20px;
  border-bottom: 1px solid var(--c-border);
  background: #FAFBFD;
}
.panel-title {
  display: inline-flex; align-items: center; gap: 7px;
  font-size: 12px; font-weight: 700;
  letter-spacing: 0.3px;
  color: var(--c-text);
  text-transform: uppercase;
}
.panel-title svg { color: var(--c-primary); }
.panel-tag {
  margin-left: 6px;
  font-size: 10px; font-weight: 600;
  padding: 1px 8px; border-radius: 10px;
  background: var(--c-bg); border: 1px solid var(--c-border);
  color: var(--c-text-sub);
  text-transform: none; letter-spacing: 0;
  font-family: var(--f-num);
}
.panel-actions { display: flex; gap: 8px; align-items: center; }

/* ===== 按钮 ===== */
.btn {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 12px; padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid var(--c-border-strong);
  background: var(--c-surface); color: var(--c-text);
  cursor: pointer; transition: all 0.15s; font-weight: 500;
}
.btn:hover:not(:disabled) { border-color: var(--c-primary); color: var(--c-primary); }
.btn:disabled { opacity: 0.5; cursor: not-allowed; }
.btn-sm { font-size: 11px; padding: 5px 10px; }
.btn-ghost { background: transparent; border-color: var(--c-border); color: var(--c-text-sub); }
.btn-ghost:hover:not(:disabled) { border-color: var(--c-primary); color: var(--c-primary); background: var(--c-primary-soft); }

/* 保存指示器 */
.save-indicator {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 11px; padding: 3px 10px; border-radius: 999px;
  background: var(--c-bg); color: var(--c-text-muted);
  border: 1px solid var(--c-border);
  font-weight: 500;
  transition: all 0.2s;
  font-family: var(--f-num);
}
.save-indicator.si-saved { color: #15803d; border-color: #BBF7D0; background: #F0FDF4; }
.save-indicator.si-saving { color: #2563eb; border-color: #BFDBFE; background: #EFF6FF; }
.save-indicator.si-dirty { color: var(--c-text-sub); border-color: var(--c-border-strong); }
.save-indicator.si-error { color: #b91c1c; border-color: #FECACA; background: #FEF2F2; }
.save-indicator svg.spin { animation: spin 0.8s linear infinite; }

.btn-send {
  background: var(--c-primary); border-color: var(--c-primary-deep);
  color: #fff; font-weight: 600; font-size: 13px; padding: 9px 22px;
  box-shadow: 0 2px 8px rgba(232,32,22,0.28);
}
.btn-send:hover:not(:disabled) {
  background: var(--c-primary-deep);
  transform: translateY(-1px);
  box-shadow: 0 4px 12px rgba(232,32,22,0.35);
}
.btn-ignore {
  background: var(--c-surface);
  border-color: var(--c-border-strong);
  color: var(--c-text-sub);
}
.btn-ignore:hover:not(:disabled) { border-color: var(--c-danger); color: var(--c-danger); }

/* ===== 商品卡片列表 ===== */
.cards {
  display: flex; flex-direction: column;
  gap: 1px;
  padding: 0;
  background: var(--c-border);
}

.pcard {
  position: relative;
  background: var(--c-surface);
  padding: 20px 24px 18px;
  padding-left: 32px;
  transition: background 0.15s;
}
.pcard:hover {
  background: #FCFDFE;
}
.pcard.active {
  background: #FAFBFD;
}

/* 左侧竖线装饰 */
.pcard-accent {
  position: absolute;
  left: 16px;
  top: 20px;
  bottom: 20px;
  width: 2px;
  background: linear-gradient(180deg, var(--c-primary) 0%, rgba(232,32,22,0.25) 100%);
  border-radius: 2px;
}
.pcard.active .pcard-accent {
  background: var(--c-primary);
  box-shadow: 0 0 8px var(--c-primary-glow);
}

.pcard-badge {
  position: absolute;
  top: 16px; right: 20px;
  padding: 3px 10px;
  font-size: 11px; font-family: var(--f-num); font-weight: 700;
  color: var(--c-primary);
  background: var(--c-primary-soft);
  border-radius: 4px;
  letter-spacing: 0.5px;
}

/* ===== 头部区 ===== */
.pcard-body { min-width: 0; display: flex; flex-direction: column; gap: 14px; }

.pcard-head {
  display: flex; align-items: center; justify-content: space-between;
  gap: 20px;
  padding-right: 50px; /* 为 badge 留空间 */
  white-space: nowrap;
}
.pcard-title-wrap {
  flex: 1; min-width: 0;
  display: flex; align-items: baseline; gap: 8px;
  overflow: hidden;
}
.pcard-oe-num {
  font-size: 15px; font-weight: 700;
  color: var(--c-text);
  letter-spacing: 0.5px;
}
.pcard-oe-sep {
  color: var(--c-text-muted);
  font-size: 14px;
}
.pcard-product-name {
  font-size: 14px; font-weight: 500;
  color: var(--c-text-sub);
  overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap;
}
.pcard-price {
  display: flex; align-items: baseline; gap: 8px;
  flex-shrink: 0;
}
.pp-label {
  font-size: 11px; font-weight: 500;
  color: var(--c-text-muted);
  letter-spacing: 0.5px;
}
.pp-value {
  font-size: 18px; font-weight: 700;
  color: var(--c-text);
}

/* ===== 品牌详情表格 ===== */
.pcard-detail {
  display: flex; flex-direction: column; gap: 12px;
}

/* 表格容器 */
.pd-table {
  border: 1px solid var(--c-border);
  border-radius: 6px;
  overflow: hidden;
}
.pd-table-head {
  display: grid;
  grid-template-columns: 2fr 1fr 1fr 0.8fr;
  background: var(--c-bg);
  border-bottom: 1px solid var(--c-border);
}
.pd-table-head .pd-col {
  padding: 10px 14px;
  font-size: 11px; font-weight: 600;
  color: var(--c-text-muted);
  letter-spacing: 0.3px;
  text-transform: none;
}
.pd-table-row {
  display: grid;
  grid-template-columns: 2fr 1fr 1fr 0.8fr;
  border-bottom: 1px solid var(--c-border);
  transition: background 0.15s;
}
.pd-table-row:last-child { border-bottom: none; }
.pd-table-row:hover { background: var(--c-panel); }
.pd-col {
  padding: 10px 14px;
  font-size: 13px;
  display: flex; align-items: center; gap: 6px;
}
.pd-col-cost, .pd-col-stock { justify-content: flex-start; }
.pd-col-retail { justify-content: flex-start; }
.pd-col-editable { padding: 4px 14px; }

.pd-brand-oe {
  font-size: 11px; font-weight: 500;
  color: var(--c-text-muted);
}
.pd-brand-name {
  font-size: 13px; font-weight: 500;
  color: var(--c-text);
}
.pd-brand-name.red { color: var(--c-primary); font-weight: 600; }
.pd-brand-name.orange { color: #C2410C; font-weight: 600; }

/* 规格标签 */
.pd-spec-tag {
  font-size: 10px; font-weight: 500;
  padding: 1px 8px; border-radius: 3px;
  background: var(--c-primary-soft);
  color: var(--c-primary);
}

/* 找不到产品提示 */
.pd-not-found {
  display: flex; align-items: center; gap: 8px;
  padding: 20px 14px;
  justify-content: center;
  font-size: 13px; font-weight: 500;
  color: var(--c-text-muted);
  background: var(--c-bg);
  border: 1px dashed var(--c-border);
  border-radius: 6px;
}
.pd-not-found svg { color: var(--c-text-muted); flex-shrink: 0; }

/* 头部找不到产品文字 */
.pcard-not-found {
  font-size: 13px; font-weight: 500;
  color: var(--c-text-muted);
}

.pd-stat-input {
  font-family: var(--f-num);
  font-size: 13px; font-weight: 600;
  color: var(--c-text);
  background: transparent;
  border: 1px solid transparent;
  border-bottom: 1px dashed var(--c-border-strong);
  border-radius: 3px;
  width: 100%;
  padding: 4px 6px;
  outline: none;
  transition: border-color 0.15s, background 0.15s;
}
.pd-stat-input:hover {
  background: var(--c-bg);
}
.pd-stat-input:focus {
  border-color: var(--c-primary);
  border-bottom-style: solid;
  background: var(--c-primary-soft);
  color: var(--c-primary);
}
.pd-stat-input::-webkit-outer-spin-button,
.pd-stat-input::-webkit-inner-spin-button {
  -webkit-appearance: none; margin: 0;
}
.pd-stat-input[type=number] { -moz-appearance: textfield; }
.pd-unknown { color: var(--c-text-muted); font-family: var(--f-num); font-size: 12px; }

/* ===== 手动报价区 ===== */
.pd-manual {
  padding-top: 12px;
  margin-top: 4px;
}
.pd-manual-head {
  display: flex; justify-content: space-between; align-items: center;
  margin-bottom: 8px;
}
.pd-manual-title {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 12px; font-weight: 600;
  color: var(--c-text);
  letter-spacing: 0.3px;
}
.pd-manual-title svg { color: var(--c-primary); }
.pd-manual-add {
  display: inline-flex; align-items: center; gap: 3px;
  font-size: 12px; font-weight: 500;
  padding: 4px 12px; border-radius: 4px;
  border: 1px solid var(--c-border-strong);
  background: var(--c-surface);
  color: var(--c-text-sub);
  cursor: pointer;
  transition: all 0.15s;
}
.pd-manual-add:hover {
  border-color: var(--c-primary);
  color: var(--c-primary);
  background: var(--c-primary-soft);
}

/* 手动报价列表 */
.pd-mq-list {
  display: flex; flex-direction: column; gap: 4px;
  margin-bottom: 6px;
}
.pd-mq-item {
  display: flex; justify-content: space-between; align-items: center;
  padding: 6px 12px;
  background: var(--c-bg);
  border: 1px solid var(--c-border);
  border-radius: 4px;
  font-size: 12px;
}
.pd-mq-content {
  display: inline-flex; align-items: center; gap: 10px;
  min-width: 0; flex: 1;
}
.pd-mq-brand {
  font-weight: 500;
  color: var(--c-text);
}
.pd-mq-price {
  font-weight: 700;
  color: var(--c-primary);
}
.pd-mq-remark {
  color: var(--c-text-sub);
}
.pd-mq-oe {
  font-size: 11px;
  color: var(--c-text-muted);
}
.pd-mq-del {
  width: 20px; height: 20px;
  display: flex; align-items: center; justify-content: center;
  border: none; background: transparent;
  color: var(--c-text-muted);
  border-radius: 4px;
  cursor: pointer;
  transition: all 0.15s;
  flex-shrink: 0;
}
.pd-mq-del:hover {
  background: var(--c-danger);
  color: #fff;
}

/* 添加表单 */
.pd-mq-form {
  background: var(--c-panel);
  border: 1px solid var(--c-border);
  border-radius: 6px;
  padding: 10px;
}
.pd-mq-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin-bottom: 8px;
}
.pd-mq-row:last-of-type { margin-bottom: 8px; }
.pd-mq-input {
  width: 100%;
  font-size: 12px;
  padding: 6px 10px;
  border: 1px solid var(--c-border);
  border-radius: 5px;
  background: var(--c-surface);
  color: var(--c-text);
  outline: none;
  transition: border-color 0.15s;
  box-sizing: border-box;
}
.pd-mq-input:focus {
  border-color: var(--c-primary);
}
.pd-mq-input::placeholder {
  color: var(--c-text-muted);
}
.pd-mq-actions {
  display: flex; justify-content: flex-end; gap: 6px;
}
.pd-mq-btn-ok {
  font-size: 11px; font-weight: 600;
  padding: 5px 14px;
  border: none;
  border-radius: 5px;
  background: var(--c-primary);
  color: #fff;
  cursor: pointer;
  transition: background 0.15s;
}
.pd-mq-btn-ok:hover { background: var(--c-primary-deep); }
.pd-mq-btn-cancel {
  font-size: 11px; font-weight: 500;
  padding: 5px 12px;
  border: 1px solid var(--c-border-strong);
  border-radius: 5px;
  background: transparent;
  color: var(--c-text-sub);
  cursor: pointer;
  transition: all 0.15s;
}
.pd-mq-btn-cancel:hover {
  border-color: var(--c-text-muted);
  color: var(--c-text);
}

.num { font-family: var(--f-num); }

.brand-tag {
  display: inline-block; font-size: 11px; padding: 2px 10px; border-radius: 999px;
  background: var(--c-bg); color: var(--c-text);
  border: 1px solid var(--c-border);
  font-weight: 500;
}
.brand-tag.red { background: var(--c-primary-soft); color: var(--c-primary); border-color: transparent; font-weight: 600; }

/* ===== 话术 ===== */
.quote-text {
  margin: 0; padding: 18px 22px;
  font-size: 13px; line-height: 1.8;
  font-family: var(--f-num), inherit;
  color: var(--c-text);
  background: var(--c-navy-900);
  color-scheme: dark;
  border: none;
  white-space: pre-wrap; word-break: break-word;
  max-height: 340px; overflow-y: auto;
  color: #E2E8F0;
  border-radius: 0;
}

/* ===== 发送面板 ===== */
.send-row {
  padding: 20px;
  display: flex; justify-content: flex-end; gap: 12px;
  border-top: 1px solid var(--c-border);
  background: #FAFBFD;
}
.sent-hint {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 11px; color: #15803d; font-weight: 600;
  padding: 4px 12px; border-radius: 999px;
  background: #F0FDF4;
  border: 1px solid #BBF7D0;
}

/* ===== 卡片联动闪烁 ===== */
.pcard.row-flash {
  border-color: var(--c-primary) !important;
  box-shadow: 0 0 0 3px var(--c-primary-glow) !important;
  transition: all 0.3s;
}

/* ===== 响应式 ===== */
@media (max-width: 1280px) {
  .grid { grid-template-columns: 240px 1fr 320px; gap: 12px; }
}
@media (max-width: 1100px) {
  .grid { grid-template-columns: 1fr; }
  .sidebar, .quote-col { position: static; max-height: none; overflow: visible; }
}
@media (max-width: 700px) {
  .hero { padding: 14px 18px; border-radius: 10px; }
  .hero-title { font-size: 16px; }
  .main { padding: 14px 12px 40px; }

  /* 卡片内边距缩小 */
  .pcard { padding: 16px 16px 14px; padding-left: 24px; }
  .pcard-accent { left: 10px; top: 16px; bottom: 16px; }
  .pcard-head { flex-wrap: wrap; gap: 8px; }
  .pcard-price { width: 100%; justify-content: flex-end; }

  /* 表格横向滚动 */
  .pcard-detail { overflow-x: auto; }
  .pd-table { min-width: 480px; }
  .pd-table-head, .pd-table-row {
    grid-template-columns: 1.5fr 1fr 1fr 0.8fr;
  }

  /* 手动报价表单自适应 */
  .pd-mq-row { grid-template-columns: 1fr; }
}

/* ===== 爆炸图弹窗 ===== */
.explosion-dialog :deep(.el-dialog__header) {
  margin: 0; padding: 16px 20px;
  border-bottom: 1px solid var(--c-border);
}
.explosion-dialog :deep(.el-dialog__body) {
  padding: 0;
  overflow: hidden;
}
.explosion-dialog :deep(.el-dialog__footer) {
  padding: 10px 20px 14px;
  border-top: 1px solid var(--c-border);
  text-align: left;
}
.expl-header {
  display: flex; align-items: center; gap: 12px;
}
.expl-title { font-size: 15px; font-weight: 600; color: var(--c-text); }
.expl-oe {
  font-size: 11px; font-family: var(--f-num);
  padding: 2px 8px; border-radius: 4px;
  background: var(--c-bg); color: var(--c-text-sub);
  border: 1px solid var(--c-border);
}

.expl-body {
  display: grid; grid-template-columns: 260px 1fr;
  height: 600px;
  overflow: hidden;
}
.expl-loading, .expl-empty {
  grid-column: 1 / -1;
  display: grid; place-items: center; gap: 10px;
  padding: 60px 20px;
  color: var(--c-text-sub);
  font-size: 13px;
}
.expl-empty-icon { font-size: 36px; }

/* 左：配件清单 */
.expl-list {
  border-right: 1px solid var(--c-border);
  display: flex; flex-direction: column;
  background: var(--c-panel);
  min-height: 0;
}
.expl-list-title {
  padding: 12px 16px;
  font-size: 12px; font-weight: 700;
  color: var(--c-text-sub);
  border-bottom: 1px solid var(--c-border);
  letter-spacing: 0.5px; text-transform: uppercase;
}
.expl-list-scroll { flex: 1; overflow-y: auto; padding: 8px; }
.expl-list-item {
  display: flex; gap: 10px; align-items: flex-start;
  padding: 10px; border-radius: 6px;
  margin-bottom: 4px; cursor: pointer;
  transition: background 0.15s;
}
.expl-list-item:hover { background: var(--c-primary-soft); }
.expl-label {
  flex-shrink: 0; width: 22px; height: 22px;
  display: grid; place-items: center;
  font-size: 11px; font-weight: 700;
  background: var(--c-primary); color: #fff;
  border-radius: 50%; font-family: var(--f-num);
}
.expl-item-info { flex: 1; min-width: 0; }
.expl-item-name {
  font-size: 12px; font-weight: 600;
  color: var(--c-text);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.expl-item-sub {
  display: flex; justify-content: space-between; gap: 8px;
  font-size: 10px; color: var(--c-text-sub);
  margin-top: 3px;
}
.expl-item-sub span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.expl-item-price { color: var(--c-primary); font-weight: 600; flex-shrink: 0; }

/* 右：爆炸图 */
.expl-image-wrap {
  background: #fff;
  display: grid; place-items: center;
  padding: 20px;
  overflow: auto;
}
.expl-image {
  max-width: 100%; max-height: 560px;
  object-fit: contain;
  border-radius: 6px;
  background: #fff;
}
.expl-no-img {
  color: var(--c-text-sub);
  text-align: center; font-size: 13px;
}

.expl-footer-tip {
  font-size: 11px; color: var(--c-text-muted);
}
</style>
