<script setup>
/** CRM 客户绑定弹窗：搜索 CRM 客户 → 选中 → 填备注 → 确认绑定。
 *
 *  props:
 *    contactId     目标联系人 id（绑定接口用）
 *    boundList     当前已绑定的 CRM 客户列表（用于置灰已绑定项）
 *
 *  emits:
 *    close         弹窗关闭
 *    bound         绑定成功 { partner_id, fullname }
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { bindChatRelation, searchPartners } from '../api'

const props = defineProps({
  contactId: { type: [String, Number], required: true },
  boundList: { type: Array, default: () => [] },
})
const emit = defineEmits(['close', 'bound'])

const keyword = ref('')
const loading = ref(false)
const searching = ref(false)
const list = ref([])
const selected = ref(null)
const bindRemark = ref('')
let debounceTimer = null
onBeforeUnmount(() => clearTimeout(debounceTimer))

const boundIds = computed(() =>
  new Set((props.boundList || []).map((b) => b.partner_id))
)

function onKeywordInput() {
  clearTimeout(debounceTimer)
  const kw = keyword.value.trim()
  if (!kw) {
    list.value = []
    selected.value = null
    return
  }
  debounceTimer = setTimeout(() => doSearch(kw), 280)
}

async function doSearch(kw) {
  searching.value = true
  try {
    const data = await searchPartners(kw)
    list.value = data?.list || []
  } catch (e) {
    ElMessage.error(e.message || '搜索失败')
    list.value = []
  } finally {
    searching.value = false
  }
}

function selectPartner(p) {
  if (boundIds.value.has(p.partner_id)) return
  if (selected.value?.partner_id === p.partner_id) {
    selected.value = null
  } else {
    selected.value = p
  }
}

async function confirmBind() {
  if (!selected.value || loading.value) return
  loading.value = true
  try {
    await bindChatRelation({
      row_id: props.contactId,
      partner_id: selected.value.partner_id,
      bind_remark: bindRemark.value.trim(),
    })
    ElMessage.success(`已绑定 CRM 客户「${selected.value.fullname}」`)
    emit('bound', { partner_id: selected.value.partner_id, fullname: selected.value.fullname })
    emit('close')
  } catch (e) {
    ElMessage.error(e.message || '绑定失败')
  } finally {
    loading.value = false
  }
}

function levelClass(name) {
  if (!name) return ''
  if (name.includes('VIP')) return 'vip'
  if (name.startsWith('A')) return 'a'
  if (name.startsWith('B')) return 'b'
  return ''
}
</script>

<template>
  <el-dialog
    :model-value="true"
    title="绑定 CRM 客户"
    width="520px"
    :append-to-body="true"
    @close="emit('close')"
  >
    <el-input
      v-model="keyword"
      placeholder="搜索客户名称 / 简称 / 联系人 / 电话 / ID"
      clearable
      :prefix-icon="Search"
      @input="onKeywordInput"
    />

    <div class="hint-row">
      <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>
      支持按客户全名、简称、联系人、电话片段、ID 或区域搜索
    </div>

    <div class="result-scroll">
      <div v-if="searching" class="center-loading">
        <el-icon class="is-loading" :size="16"><Loading /></el-icon>
        <span>搜索中…</span>
      </div>

      <div v-else-if="!keyword.trim()" class="empty-tip">输入关键词开始搜索</div>
      <div v-else-if="!list.length" class="empty-tip">未找到匹配的 CRM 客户</div>

      <button
        v-for="p in list"
        :key="p.partner_id"
        type="button"
        class="partner-row"
        :class="{
          on: selected?.partner_id === p.partner_id,
          'already-bound': boundIds.has(p.partner_id),
        }"
        :disabled="boundIds.has(p.partner_id)"
        @click="selectPartner(p)"
      >
        <span class="ava">{{ (p.short_name || p.fullname)[0] }}</span>
        <span class="main">
          <span class="name">{{ p.fullname }}</span>
          <span class="lvl-tag" :class="levelClass(p.level_name)">{{ p.level_name }}</span>
          <span class="meta">
            <span v-if="p.contacts">{{ p.contacts }}</span>
            <span class="sep" v-if="p.contacts && p.contacts_phone">·</span>
            <span v-if="p.contacts_phone">{{ p.contacts_phone }}</span>
            <span class="sep" v-if="p.region">·</span>
            <span v-if="p.region">{{ p.region }}</span>
            <span class="sep">·</span>
            <span class="id">ID {{ p.partner_id }}</span>
          </span>
        </span>
        <span v-if="boundIds.has(p.partner_id)" class="bound-tag">已绑定</span>
        <span v-else class="pick-dot" :class="{ on: selected?.partner_id === p.partner_id }"></span>
      </button>
    </div>

    <div v-if="selected" class="remark-row">
      <el-input
        v-model="bindRemark"
        placeholder="绑定备注（可选）：如 老板微信 / 采购负责人 / 财务对接…"
        maxlength="100"
        clearable
      />
    </div>

    <template #footer>
      <el-button @click="emit('close')">取消</el-button>
      <el-button type="primary" :disabled="!selected" :loading="loading" @click="confirmBind">
        确认绑定
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.hint-row {
  display: flex; align-items: center; gap: 4px;
  margin-top: 6px;
  font-size: 11px; color: var(--c-text-sub);
}
.result-scroll {
  margin-top: 10px;
  max-height: 360px; overflow-y: auto;
}
.center-loading {
  display: flex; align-items: center; justify-content: center; gap: 6px;
  padding: 24px; color: var(--c-text-sub); font-size: 12px;
}
.empty-tip {
  text-align: center; padding: 24px;
  font-size: 12px; color: var(--c-text-sub);
}

.partner-row {
  display: flex; align-items: center; gap: 10px;
  width: 100%;
  padding: 10px 12px;
  margin-bottom: 4px;
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: #fff;
  cursor: pointer;
  text-align: left;
  font-family: inherit;
  transition: border-color 0.15s, background 0.15s;
}
.partner-row:hover:not(:disabled) { border-color: var(--c-primary); background: var(--c-primary-soft); }
.partner-row.on { border-color: var(--c-primary); background: var(--c-primary-soft); }
.partner-row.already-bound { opacity: 0.55; cursor: not-allowed; }

.ava {
  width: 34px; height: 34px; flex-shrink: 0;
  border-radius: var(--r-sm);
  background: var(--c-warn); color: #fff;
  font-size: 14px; font-weight: 600;
  display: flex; align-items: center; justify-content: center;
}
.main { flex: 1; min-width: 0; }
.name { font-size: 13px; font-weight: 600; color: var(--c-text); }
.lvl-tag {
  display: inline-block; margin-left: 6px;
  font-size: 10px; line-height: 16px; padding: 0 6px; border-radius: 3px;
  font-weight: 600;
  background: #f4f6fa; color: var(--c-text-sub); border: 1px solid var(--c-border);
}
.lvl-tag.vip { background: #fff3e6; color: #b35c00; border-color: #ffcf99; }
.lvl-tag.a { background: #fff7d6; color: #8a6d00; border-color: #ffe07a; }
.lvl-tag.b { background: #e8f7ee; color: #1a7f4b; border-color: #b5e3c9; }

.meta {
  display: block; margin-top: 2px;
  font-size: 11px; color: var(--c-text-sub);
}
.meta .sep { margin: 0 4px; color: var(--c-border-strong); }
.meta .id { font-family: var(--font-num); color: var(--c-border-strong); }

.bound-tag {
  flex-shrink: 0;
  font-size: 10px; line-height: 16px; padding: 0 6px; border-radius: 3px;
  background: #e8f7ee; color: #1a7f4b; border: 1px solid #b5e3c9;
}
.pick-dot {
  width: 18px; height: 18px; flex-shrink: 0;
  border-radius: 50%;
  border: 2px solid var(--c-border-strong);
  background: #fff;
  transition: border-color 0.15s, background 0.15s;
}
.pick-dot.on {
  border-color: var(--c-primary);
  background: var(--c-primary);
  background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='3' stroke-linecap='round' stroke-linejoin='round'><polyline points='20 6 9 17 4 12'/></svg>");
  background-size: 12px; background-position: center; background-repeat: no-repeat;
}

.remark-row {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--c-border);
}
</style>
