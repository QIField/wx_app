<script setup>
/** 拓展中心 —— 八大功能按钮启动页（新开标签页承载） */
import { iconMap } from './launcherIcons'

// 八大功能按钮配置（key 同时作为 iconMap 的索引）
const features = [
  { key: 'product',  name: '产品智控中心' },
  { key: 'customer', name: '客户经营中心' },
  { key: 'order',    name: '订单履约中心' },
  { key: 'supply',   name: '供应链同源中心' },
  { key: 'sales',    name: '销售作战中心' },
  { key: 'ai',       name: '智能会话引擎' },
  { key: 'decision', name: '数智决策中心' },
  { key: 'system',   name: '系统管控中心' },
]

function onFeatureClick(item) {
  // 功能占位：后期接入真实跳转
  console.log('[Launcher] 点击:', item.name)
}
</script>

<template>
  <div class="launcher-root">
    <header class="l-header">
      <div class="l-brand">
        <div class="l-logo">
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>
            <rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>
          </svg>
        </div>
        <span class="l-title">拓展中心</span>
      </div>
      <div class="l-sub">SI · MESSAGE WORKBENCH</div>
    </header>

    <main class="l-main">
      <div class="l-grid">
        <button
          v-for="f in features"
          :key="f.key"
          class="l-card"
          @click="onFeatureClick(f)"
        >
          <div class="l-icon-wrap">
            <component :is="iconMap[f.key]" />
          </div>
          <span class="l-label">{{ f.name }}</span>
        </button>
      </div>
    </main>
  </div>
</template>

<style scoped>
.launcher-root {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  /* 与工作台一致的深蓝极光渐变背景 */
  background:
    radial-gradient(500px 300px at 15% 10%, rgba(29, 93, 228, 0.25), transparent 70%),
    radial-gradient(400px 280px at 85% 90%, rgba(34, 211, 238, 0.12), transparent 70%),
    linear-gradient(135deg, #0e1c3d 0%, #14264d 50%, #1b3468 100%);
  color: #fff;
}

.l-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 18px 40px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}
.l-brand { display: flex; align-items: center; gap: 12px; }
.l-logo {
  width: 36px; height: 36px;
  display: flex; align-items: center; justify-content: center;
  border-radius: 10px;
  background: linear-gradient(135deg, #2f6ff0, #6d4de0);
  box-shadow: 0 0 16px rgba(29, 93, 228, 0.5);
}
.l-title {
  font-size: 18px; font-weight: 600; letter-spacing: 2px;
  background: linear-gradient(90deg, #ffffff 30%, #a8c6ff 100%);
  -webkit-background-clip: text; background-clip: text;
  -webkit-text-fill-color: transparent;
}
.l-sub {
  font-size: 11px; color: rgba(255, 255, 255, 0.4);
  letter-spacing: 1px;
  font-family: 'Bahnschrift', 'DIN Alternate', sans-serif;
}

.l-main {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px;
}

.l-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 20px;
  max-width: 880px;
  width: 100%;
}

.l-card {
  position: relative;
  aspect-ratio: 1 / 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
  padding: 24px 16px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 14px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.08), rgba(255, 255, 255, 0.03));
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  cursor: pointer;
  color: rgba(255, 255, 255, 0.85);
  transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
  overflow: hidden;
}
.l-card::before {
  content: '';
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(168, 198, 255, 0.5), transparent);
  opacity: 0;
  transition: opacity 0.25s;
}
.l-card:hover {
  transform: translateY(-4px);
  border-color: rgba(168, 198, 255, 0.5);
  background: linear-gradient(180deg, rgba(29, 93, 228, 0.3), rgba(29, 93, 228, 0.1));
  box-shadow:
    0 8px 32px rgba(29, 93, 228, 0.35),
    0 0 0 1px rgba(168, 198, 255, 0.25),
    inset 0 1px 0 rgba(255, 255, 255, 0.2);
  color: #fff;
}
.l-card:hover::before { opacity: 1; }
.l-card:active { transform: translateY(-1px) scale(0.98); }

.l-icon-wrap {
  width: 56px; height: 56px;
  display: flex; align-items: center; justify-content: center;
  border-radius: 14px;
  background: linear-gradient(135deg, rgba(47, 111, 240, 0.3), rgba(109, 77, 224, 0.3));
  border: 1px solid rgba(168, 198, 255, 0.2);
  color: #a8c6ff;
  transition: all 0.25s;
}
.l-card:hover .l-icon-wrap {
  background: linear-gradient(135deg, #2f6ff0, #6d4de0);
  border-color: rgba(255, 255, 255, 0.3);
  color: #fff;
  box-shadow: 0 0 20px rgba(47, 111, 240, 0.5);
}

.l-label {
  font-size: 14px;
  font-weight: 500;
  letter-spacing: 1px;
}

@media (max-width: 768px) {
  .l-grid { grid-template-columns: repeat(2, 1fr); }
  .l-header { padding: 14px 20px; }
  .l-main { padding: 24px 16px; }
}
</style>
