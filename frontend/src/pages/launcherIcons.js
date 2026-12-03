/** LauncherPage 内联 SVG 图标组件
 * 统一用 h('svg', {...}) 构造，避免依赖 Element Plus Icons 的按需引入配置。 */
import { h } from 'vue'

/** 生成标准样式的 SVG vnode */
function svgInner(innerHTML) {
  return h('svg', {
    viewBox: '0 0 24 24',
    width: 28, height: 28,
    fill: 'none',
    stroke: 'currentColor',
    'stroke-width': 1.8,
    'stroke-linecap': 'round',
    'stroke-linejoin': 'round',
    innerHTML,
  })
}

export const iconMap = {
  // 产品智控中心：芯片
  product: svgInner(
    '<rect x="4" y="4" width="16" height="16" rx="2"/>' +
    '<rect x="9" y="9" width="6" height="6"/>' +
    '<path d="M9 2v2"/><path d="M15 2v2"/>' +
    '<path d="M9 20v2"/><path d="M15 20v2"/>' +
    '<path d="M2 9h2"/><path d="M2 15h2"/>' +
    '<path d="M20 9h2"/><path d="M20 15h2"/>'
  ),
  // 客户经营中心：多用户 + 增长箭头
  customer: svgInner(
    '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/>' +
    '<circle cx="9" cy="7" r="4"/>' +
    '<path d="M22 21v-2a4 4 0 0 0-3-3.87"/>' +
    '<path d="M16 3.13a4 4 0 0 1 0 7.75"/>' +
    '<polyline points="17 11 19 13 23 9"/>'
  ),
  // 订单履约中心：物流卡车
  order: svgInner(
    '<path d="M3 7h11v10H3z"/>' +
    '<path d="M14 10h4l3 3v4h-7z"/>' +
    '<circle cx="7" cy="18" r="2"/><circle cx="17" cy="18" r="2"/>'
  ),
  // 供应链同源中心：网络节点互联
  supply: svgInner(
    '<circle cx="12" cy="12" r="3"/>' +
    '<circle cx="4" cy="4" r="2"/><circle cx="20" cy="4" r="2"/>' +
    '<circle cx="4" cy="20" r="2"/><circle cx="20" cy="20" r="2"/>' +
    '<path d="M5.5 5.5 10 10"/>' +
    '<path d="M18.5 5.5 14 10"/>' +
    '<path d="M5.5 18.5 10 14"/>' +
    '<path d="M18.5 18.5 14 14"/>'
  ),
  // 销售作战中心：靶心
  sales: svgInner(
    '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>' +
    '<path d="M12 2v4"/><path d="M12 18v4"/>' +
    '<path d="M2 12h4"/><path d="M18 12h4"/>'
  ),
  // 智能会话引擎：AI 机器人
  ai: svgInner(
    '<rect x="3" y="11" width="18" height="10" rx="2"/>' +
    '<circle cx="12" cy="5" r="2"/><path d="M12 7v4"/>' +
    '<line x1="8" y1="16" x2="8" y2="16"/><line x1="16" y1="16" x2="16" y2="16"/>' +
    '<line x1="10" y1="15" x2="10" y2="17"/><line x1="14" y1="15" x2="14" y2="17"/>'
  ),
  // 数智决策中心：增长趋势
  decision: svgInner(
    '<path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/>'
  ),
  // 系统管控中心：盾牌
  system: svgInner(
    '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>' +
    '<circle cx="12" cy="12" r="2.5"/>' +
    '<path d="M12 9.5V7"/><path d="M12 14.5V17"/>'
  ),
}
