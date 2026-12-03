<script setup>
/** 统一备注编辑器 —— 微信设置页风格，行内直接编辑 + 即时保存。
 *  交互：
 *   · 文本行（备注名称、客户等级）— 点击即编辑，回车或失焦自动保存
 *   · 开关行（自动报价、OE详号）   — 点击开关立即保存
 *   · 标签行                      — 回车添加 / 点击 × 删除，立即保存
 *  由 ChatSidePanel 与 ContactDetail 复用，数据源统一走 remark-config API。 */
import { nextTick, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

const props = defineProps({
  fetch: { type: Function, required: true },
  save:  { type: Function, required: true },
  targetKey: { type: [String, Number], default: '' },
})
const emit = defineEmits(['saved'])

/** 客户等级（与后端 ContactRemarkConfig.ALLOWED_LEVELS 同步） */
const LEVEL_OPTIONS = [
  { key: 'vip_a',   label: 'VIP-A · 月结大客户' },
  { key: 'vip_b',   label: 'VIP-B · 月结' },
  { key: 'normal',  label: '普通客户' },
]

/** 自动报价模式：联系人级独立设置。
 *  preview → 仅侧边预览，等人工发（默认值）
 *  auto → 识别成功自动回复
 */
const MODE_OPTIONS = [
  { key: 'preview', label: '仅预览' },
  { key: 'auto',    label: '自动发送' },
]

/* ---------- 状态 ---------- */
const loading = ref(false)
const loadErr = ref('')
const cfg = ref(null)

/** 每行独立的编辑态：'idle' | 'editing' */
const editState = reactive({
  name:  'idle',
})

/** 每行独立的保存中标记（用于右侧小 loading 指示） */
const saving = reactive({
  name:  false,
  quote: false,
  oe:    false,
  level: false,
  mode:  false,
  tags:  false,
})

/** 文本输入用的草稿（只有编辑中的行才持有） */
const draftName  = ref('')
const tagInput   = ref('')
const err        = ref('')

/** template ref：用于 nextTick 后 focus */
const nameInputRef = ref(null)

/* ---------- 加载 ---------- */
async function load() {
  if (!props.targetKey) { cfg.value = null; return }
  loading.value = true
  loadErr.value = ''
  try {
    cfg.value = await props.fetch(props.targetKey)
  } catch (e) {
    cfg.value = null
    loadErr.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

watch(
  () => props.targetKey,
  () => {
    editState.name = 'idle'
    err.value = ''
    load()
  },
  { immediate: true },
)

/* ---------- 文本行：点击即编辑 ---------- */
function startEditName() {
  if (!cfg.value || saving.name) return
  draftName.value = cfg.value.remark_name || ''
  editState.name  = 'editing'
  err.value = ''
  nextTick(() => {
    const el = nameInputRef.value
    if (el) { el.focus(); el.select() }
  })
}

/** 回车保存 */
function onNameEnter()  { persistName() }

/** 失焦保存（点击外部） */
function onNameBlur(e) {
  if (e.relatedTarget && e.relatedTarget.closest('.rk-row.level')) return
  persistName()
}

/* ---------- 文本行保存 ---------- */
async function persistName() {
  if (editState.name !== 'editing' || saving.name) return
  const trimmed = draftName.value.trim()
  if (trimmed.length > 100) { err.value = '备注不能超过 100 字'; return }
  saving.name = true
  try {
    cfg.value = await props.save(props.targetKey, {
      ...cfg.value,
      remark_name: trimmed,
    })
    editState.name = 'idle'
    err.value = ''
    emit('saved', cfg.value)
  } catch (e) {
    err.value = e.message || '保存失败'
  } finally {
    saving.name = false
  }
}

/* ---------- 客户等级：下拉框 change 即保存 ---------- */
async function changeLevel(e) {
  const next = e.target.value
  if (!cfg.value || saving.level || next === cfg.value.level) return
  saving.level = true
  try {
    cfg.value = await props.save(props.targetKey, { ...cfg.value, level: next || 'normal' })
    err.value = ''
    emit('saved', cfg.value)
  } catch (err_) {
    err.value = err_.message || '保存失败'
    ElMessage.error(err_.message || '保存失败')
  } finally {
    saving.level = false
  }
}

/* ---------- 自动报价模式：下拉框 change 即保存 ---------- */
async function changeMode(e) {
  const next = e.target.value
  if (!cfg.value || saving.mode) return
  const current = cfg.value.quote_mode || 'preview'
  if (next === current) return
  saving.mode = true
  try {
    cfg.value = await props.save(props.targetKey, { ...cfg.value, quote_mode: next })
    err.value = ''
    emit('saved', cfg.value)
  } catch (err_) {
    err.value = err_.message || '保存失败'
    ElMessage.error(err_.message || '保存失败')
  } finally {
    saving.mode = false
  }
}

/* ---------- 开关行：点击即保存 ---------- */
async function toggleQuote() {
  if (!cfg.value || saving.quote) return
  saving.quote = true
  const next = !cfg.value.auto_quote_enabled
  try {
    cfg.value = await props.save(props.targetKey, {
      ...cfg.value,
      auto_quote_enabled: next,
    })
    err.value = ''
    emit('saved', cfg.value)
  } catch (e) {
    cfg.value.auto_quote_enabled = !next // 回滚 UI
    err.value = e.message || '保存失败'
    ElMessage.error(e.message || '保存失败')
  } finally {
    saving.quote = false
  }
}

async function toggleOe() {
  if (!cfg.value || saving.oe) return
  saving.oe = true
  const next = !cfg.value.oe_detail_enabled
  try {
    cfg.value = await props.save(props.targetKey, {
      ...cfg.value,
      oe_detail_enabled: next,
    })
    err.value = ''
    emit('saved', cfg.value)
  } catch (e) {
    cfg.value.oe_detail_enabled = !next
    err.value = e.message || '保存失败'
    ElMessage.error(e.message || '保存失败')
  } finally {
    saving.oe = false
  }
}

/* ---------- 标签行 ---------- */
async function addTag() {
  const t = tagInput.value.trim()
  if (!t) return
  if (t.length > 12) { err.value = '单个标签不能超过 12 字'; return }
  if ((cfg.value?.tags?.length || 0) >= 10) { err.value = '标签最多 10 个'; return }
  if (cfg.value?.tags?.includes(t)) { tagInput.value = ''; return }
  const nextTags = [...(cfg.value?.tags || []), t]
  saving.tags = true
  try {
    cfg.value = await props.save(props.targetKey, { ...cfg.value, tags: nextTags })
    tagInput.value = ''
    err.value = ''
    emit('saved', cfg.value)
  } catch (e) {
    err.value = e.message || '保存失败'
    ElMessage.error(e.message || '保存失败')
  } finally {
    saving.tags = false
  }
}

async function removeTag(i) {
  const nextTags = [...(cfg.value?.tags || [])]
  nextTags.splice(i, 1)
  saving.tags = true
  try {
    cfg.value = await props.save(props.targetKey, { ...cfg.value, tags: nextTags })
    err.value = ''
    emit('saved', cfg.value)
  } catch (e) {
    err.value = e.message || '保存失败'
    ElMessage.error(e.message || '保存失败')
  } finally {
    saving.tags = false
  }
}
</script>

<template>
  <div class="rk">
    <!-- 加载态 -->
    <div v-if="loading" class="rk-state">加载中…</div>
    <div v-else-if="loadErr" class="rk-state err">{{ loadErr }}</div>

    <template v-else-if="cfg">
      <!-- ====== 备注名称（点击编辑 / 回车&失焦保存） ====== -->
      <div
        class="rk-row name"
        :class="{ editing: editState.name === 'editing' }"
        @click="startEditName"
      >
        <span class="k">备注名称</span>
        <div class="v-wrap">
          <!-- 展示态 -->
          <template v-if="editState.name !== 'editing'">
            <span class="v" :class="{ dim: !cfg.remark_name }">
              {{ cfg.remark_name || '点击填写备注' }}
            </span>
            <span class="caret">›</span>
          </template>
          <!-- 编辑态 -->
          <template v-else>
            <input
              ref="nameInputRef"
              class="rk-input"
              :value="draftName"
              maxlength="100"
              placeholder="备注名称（≤100 字）"
              @keydown.enter.prevent="onNameEnter"
              @blur="onNameBlur"
              @click.stop
              @mousedown.stop
            >
            <span v-if="saving.name" class="mini-loading" />
          </template>
        </div>
      </div>

      <!-- ====== 自动报价（开关即保存，右侧对齐） ====== -->
      <div class="rk-row">
        <span class="k">自动报价</span>
        <div class="v-wrap right-align">
          <span
            class="wx-switch"
            :class="{ on: cfg.auto_quote_enabled, busy: saving.quote }"
            @click="toggleQuote"
          ><span class="thumb" /></span>
        </div>
      </div>

      <!-- ====== 自动报价模式（下拉框 change 即保存，右对齐） ====== -->
      <div class="rk-row">
        <span class="k">报价模式</span>
        <div class="v-wrap right-align">
          <select
            class="rk-select tight"
            :value="cfg.quote_mode || 'preview'"
            :disabled="saving.mode || !cfg.auto_quote_enabled"
            @change="changeMode"
          >
            <option v-for="m in MODE_OPTIONS" :key="m.key" :value="m.key">
              {{ m.label }}
            </option>
          </select>
          <span v-if="saving.mode" class="mini-loading" />
        </div>
      </div>

      <!-- ====== OE详号（开关即保存，右侧对齐） ====== -->
      <div class="rk-row">
        <span class="k">OE详号</span>
        <div class="v-wrap right-align">
          <span
            class="wx-switch"
            :class="{ on: cfg.oe_detail_enabled, busy: saving.oe }"
            @click="toggleOe"
          ><span class="thumb" /></span>
        </div>
      </div>

      <!-- ====== 客户等级（始终下拉框，change 即保存，右对齐） ====== -->
      <div class="rk-row level">
        <span class="k">客户等级</span>
        <div class="v-wrap right-align">
          <select
            class="rk-select tight"
            :value="cfg.level || 'normal'"
            :disabled="saving.level"
            @change="changeLevel"
          >
            <option v-for="l in LEVEL_OPTIONS" :key="l.key" :value="l.key">
              {{ l.label }}
            </option>
          </select>
          <span v-if="saving.level" class="mini-loading" />
        </div>
      </div>

      <!-- ====== 标签（回车添加 / × 删除，立即保存） ====== -->
      <div class="rk-row tags">
        <span class="k">标签</span>
        <div class="v-wrap tags-wrap">
          <template v-if="!cfg.tags.length">
            <span class="v dim">暂无标签</span>
          </template>
          <template v-else>
            <span
              v-for="(t, i) in cfg.tags"
              :key="t"
              class="tag"
            >{{ t }}<button class="tag-x" @click.stop="removeTag(i)" title="删除">×</button></span>
          </template>
          <input
            v-model="tagInput"
            class="rk-input tag-input"
            :class="{ busy: saving.tags }"
            placeholder="输入后回车添加"
            maxlength="12"
            @keydown.enter.prevent="addTag"
          >
          <span class="cnt num">{{ cfg.tags.length }}/10</span>
        </div>
      </div>

      <!-- 错误提示 -->
      <div v-if="err" class="rk-err">{{ err }}</div>
    </template>
  </div>
</template>

<style scoped>
/* ================================================================
   备注编辑器 · 微信设置页风格（美化版）
   视觉：浅灰分割线、紧凑行高、克制蓝主色、语义分组呼吸感
   交互：行内编辑 / 即时保存 / 每行独立 loading / 全行 hover
   ================================================================ */

.rk {
  padding: 6px 0;
  font-size: 13px;
  user-select: none;
  --rk-k: 72px;          /* 左侧 label 固定宽度，右列全部对齐 */
}
.rk input, .rk select { user-select: text; }

/* ---------- 行：左 label + 右 value 对齐 ---------- */
.rk-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid rgba(0, 0, 0, 0.06);
  cursor: default;
  transition: background 0.14s ease;
}
.rk-row:first-of-type { border-top: none; }
.rk-row.editing { background: #f8fafd; cursor: text; }

/* 统一 hover：所有可交互行都有 hover 反馈 */
.rk-row:not(.editing):hover { background: #f2f4f8; cursor: pointer; }
.rk-row.level:not(.editing):hover,
.rk-row.tags:not(.editing):hover { cursor: default; }

/* ---------- 语义分组：用 margin + 稍强分割线拉开组间距离 ---------- */
/* 备注名称（独立一组）*/
.rk-row.name { }

/* 自动报价 / 报价模式 / OE详号 —— 归为开关功能组 */
.rk-row:nth-of-type(2) { border-top: 1px solid rgba(0, 0, 0, 0.04); }
.rk-row:nth-of-type(4) { border-bottom: none; }

/* 客户等级 / 标签 —— 归为分类信息组，与上方开关组拉开间距 */
.rk-row.level {
  margin-top: 10px;
  border-top: 1px solid rgba(0, 0, 0, 0.08);
  background: rgba(0, 0, 0, 0.015);
}
.rk-row.tags { background: rgba(0, 0, 0, 0.015); }

.k {
  flex: none;
  width: var(--rk-k);
  color: var(--c-text);
  font-weight: 500;
  font-size: 13px;
  letter-spacing: 0.1px;
}

/* value 容器：占满剩余宽度，内部元素对齐 */
.v-wrap {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.v {
  flex: 1;
  min-width: 0;
  color: var(--c-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.v.dim { color: var(--c-text-sub); }

/* ---------- 右箭头（用纯 CSS 画精致 chevron，覆盖 template 里的 › 字符） ---------- */
.caret {
  flex: none;
  width: 6px;
  height: 6px;
  margin-left: auto;
  color: transparent;       /* 隐藏原字符 */
  font-size: 0;
  position: relative;
}
.caret::after {
  content: '';
  position: absolute;
  right: 0;
  top: 50%;
  width: 6px;
  height: 6px;
  border-top: 1.5px solid #b7c0cf;
  border-right: 1.5px solid #b7c0cf;
  transform: translateY(-50%) rotate(45deg);
  transition: border-color 0.14s;
}
.rk-row:not(.editing):hover .caret::after {
  border-top-color: var(--c-primary);
  border-right-color: var(--c-primary);
}

/* ---------- 开关行：容器推到最右，开关紧贴右边缘 ---------- */
.v-wrap.right-align { justify-content: flex-end; }

/* ---------- 微信风格开关 ---------- */
.wx-switch {
  position: relative;
  width: 44px;
  height: 24px;
  flex: none;
  border-radius: 999px;
  background: #d1d5dc;
  transition: background 0.18s;
  cursor: pointer;
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.06);
}
.wx-switch .thumb {
  position: absolute;
  top: 2px; left: 2px;
  width: 20px; height: 20px;
  border-radius: 50%;
  background: #fff;
  transition: left 0.18s;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.15);
}
.wx-switch.on { background: #1aad19; }   /* 微信绿 */
.wx-switch.on .thumb { left: 22px; }
.wx-switch.busy { opacity: 0.7; pointer-events: none; }

/* ---------- 下拉框：自定义精致箭头（SVG data URI） ---------- */
.rk-select.tight {
  flex: none;
  width: 160px;
  height: 28px;
  padding: 0 10px 0 10px;
  border: 1px solid rgba(0, 0, 0, 0.1);
  border-radius: 6px;
  background-color: #fff;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'%3E%3Cpath d='M1 1l4 4 4-4' stroke='%237a869a' stroke-width='1.5' fill='none' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 10px center;
  background-size: 10px 6px;
  padding-right: 28px;
  font-family: inherit;
  font-size: 13px;
  color: var(--c-text);
  appearance: none;
  -webkit-appearance: none;
  -moz-appearance: none;
  outline: none;
  cursor: pointer;
  transition: border-color 0.14s, box-shadow 0.14s;
}
.rk-select.tight:hover {
  border-color: rgba(0, 0, 0, 0.18);
}
.rk-select.tight:focus {
  border-color: var(--c-primary);
  box-shadow: 0 0 0 3px rgba(29, 93, 228, 0.15);
  outline: none;
}
.rk-select.tight:disabled {
  opacity: 0.55;
  cursor: not-allowed;
  background-color: #f6f7fa;
}

/* ---------- 标签行 ---------- */
.tags-wrap { flex-wrap: wrap; gap: 6px; }
.tag {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 11.5px;
  padding: 2px 6px 2px 8px;
  border-radius: 10px;
  background: rgba(29, 93, 228, 0.07);
  color: var(--c-primary-deep);
  border: 1px solid rgba(29, 93, 228, 0.18);
  line-height: 18px;
  transition: background 0.14s, border-color 0.14s;
}
.tag:hover {
  background: rgba(29, 93, 228, 0.11);
  border-color: rgba(29, 93, 228, 0.26);
}
.tag-x {
  border: none; background: none; cursor: pointer;
  font-size: 13px; line-height: 1; color: var(--c-primary-deep);
  padding: 0 2px; opacity: 0.55;
  border-radius: 50%;
  transition: background 0.12s, opacity 0.12s, color 0.12s;
}
.tag-x:hover { opacity: 1; color: var(--c-danger); background: rgba(229, 72, 77, 0.1); }

.tag-input {
  flex: 1;
  min-width: 90px;
  height: 24px;
  padding: 0 8px;
  font-size: 12px;
  border: 1px dashed rgba(0, 0, 0, 0.15);
  border-radius: 4px;
  background: transparent;
  color: var(--c-text);
  outline: none;
  transition: border-color 0.14s, border-style 0.14s;
}
.tag-input:focus {
  border-style: solid;
  border-color: var(--c-primary);
  box-shadow: 0 0 0 2px rgba(29, 93, 228, 0.12);
}
.tag-input.busy { opacity: 0.6; }

.cnt { font-size: 11px; color: var(--c-text-sub); flex: none; }

/* ---------- 编辑态输入框 ---------- */
.rk-input {
  flex: 1;
  min-width: 0;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--c-primary);
  border-radius: 6px;
  font-family: inherit;
  font-size: 13px;
  color: var(--c-text);
  outline: none;
  background: #fff;
  box-shadow: 0 0 0 3px rgba(29, 93, 228, 0.15), 0 1px 2px rgba(29, 93, 228, 0.06);
}
.rk-input::placeholder { color: #9aa7bc; }

/* ---------- 行内微 loading ---------- */
.mini-loading {
  width: 14px;
  height: 14px;
  border: 2px solid rgba(0, 0, 0, 0.12);
  border-top-color: var(--c-primary);
  border-radius: 50%;
  animation: rk-spin 0.7s linear infinite;
  flex: none;
}
@keyframes rk-spin { to { transform: rotate(360deg); } }

/* ---------- 底部状态 ---------- */
.rk-err {
  padding: 6px 16px 2px;
  font-size: 12px;
  color: var(--c-danger);
}
.rk-state { padding: 20px 16px; color: var(--c-text-sub); font-size: 12px; text-align: center; }
.rk-state.err { color: var(--c-danger); }
</style>
