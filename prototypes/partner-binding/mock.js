/* mock.js — CRM 客户 + 绑定关系模拟数据
   模拟后端三方客户关联接口 v2 规范：
   partners[]: CRM 客户池
   bindings: Map<openid, [{ partner_id, fullname, level_name, region, bind_remark, bind_time }]>
*/

const PARTNERS = [
  { partner_id: 3945, fullname: '佛山鑫铃汽车配件有限公司', short_name: '佛山鑫铃', level_name: 'A级', contacts: '何俊杰', contacts_phone: '13929199515', region: '华南' },
  { partner_id: 3946, fullname: '泉州市鑫铃贸易有限公司', short_name: '泉州鑫铃', level_name: 'B级', contacts: '陈国斌', contacts_phone: '13850246652', region: '华东' },
  { partner_id: 3947, fullname: '广州鑫铃汽配连锁', short_name: '广州鑫铃', level_name: 'A级', contacts: '吴志明', contacts_phone: '13600010027', region: '华南' },
  { partner_id: 3948, fullname: '厦门鑫铃汽车服务', short_name: '厦门鑫铃', level_name: 'B级', contacts: '黄淑芬', contacts_phone: '13599558890', region: '华东' },
  { partner_id: 3949, fullname: '强记变速器拆车件', short_name: '强记', level_name: '维修厂', contacts: '邓志强', contacts_phone: '13800208822', region: '华南' },
  { partner_id: 3950, fullname: '德邦物流郑州站', short_name: '德邦-郑州', level_name: '普通', contacts: '李伟', contacts_phone: '13588887766', region: '华北' },
  { partner_id: 3951, fullname: '长沙鑫铃汽配行', short_name: '长沙鑫铃', level_name: 'B级', contacts: '冯敏', contacts_phone: '13707310055', region: '华中' },
  { partner_id: 3952, fullname: '苏州鑫铃汽车维修', short_name: '苏州鑫铃', level_name: 'A级', contacts: '高翔', contacts_phone: '13812345001', region: '华东' },
  { partner_id: 3953, fullname: '泉州鑫铃-奔驰超豪专营', short_name: '泉州超豪', level_name: 'VIP', contacts: '陈国斌', contacts_phone: '13850246652', region: '华东' },
  { partner_id: 3954, fullname: '义乌鑫铃汽配件', short_name: '义乌鑫铃', level_name: 'A级', contacts: '苏婷', contacts_phone: '13900001122', region: '华东' },
  { partner_id: 3955, fullname: '青岛鑫铃汽配商行', short_name: '青岛鑫铃', level_name: 'B级', contacts: '王大鹏', contacts_phone: '13860030888', region: '华北' },
  { partner_id: 3956, fullname: '南昌鑫铃汽车服务中心', short_name: '南昌鑫铃', level_name: '普通', contacts: '周涛', contacts_phone: '13679077788', region: '华中' },
  { partner_id: 3957, fullname: '郑州鑫铃配件城', short_name: '郑州鑫铃', level_name: 'A级', contacts: '张伟豪', contacts_phone: '13783833303', region: '华北' },
  { partner_id: 3958, fullname: '深圳鑫铃豪车维修', short_name: '深圳鑫铃', level_name: 'VIP', contacts: '徐文静', contacts_phone: '13691771688', region: '华南' },
  { partner_id: 3959, fullname: '上海鑫铃进口汽配', short_name: '上海鑫铃', level_name: 'A级', contacts: '龚丽娜', contacts_phone: '13622001111', region: '华东' },
  { partner_id: 3960, fullname: '北京鑫铃汽配中心', short_name: '北京鑫铃', level_name: 'A级', contacts: '韩冰', contacts_phone: '13501023456', region: '华北' },
  { partner_id: 3961, fullname: '西安鑫铃汽车配件城', short_name: '西安鑫铃', level_name: 'B级', contacts: '马小军', contacts_phone: '13709290011', region: '西北' },
  { partner_id: 3962, fullname: '成都鑫铃汽配连锁', short_name: '成都鑫铃', level_name: 'A级', contacts: '林晓梅', contacts_phone: '13590011223', region: '西南' },
];

/* 头像颜色池 */
const AVATAR_COLORS = ['#1d5de4', '#18a058', '#f0821e', '#0f3da8', '#1b3468', '#8b5cf6', '#ec4899', '#06b6d4'];

function avatarColorById(id) {
  return AVATAR_COLORS[id % AVATAR_COLORS.length];
}

/* 级别映射到 level-tag class */
function levelClass(levelName) {
  if (levelName === 'VIP') return 'vip';
  if (levelName === 'A级') return 'a';
  if (levelName === 'B级') return 'b';
  if (levelName === '维修厂') return 'normal';
  return 'normal';
}

/* 初始好友数据 —— 每个好友带 chat_openid（模拟微信 openid） */
const FRIENDS = [
  { id: 1,  name: '何俊杰', alias: '微信用户-8a2f', openid: 'oABC123xyz',  letter: 'H', last_msg_at: '2026-12-02 15:30' },
  { id: 2,  name: '陈国斌', alias: '微信用户-3c1b', openid: 'oDEF456uvw',  letter: 'C', last_msg_at: '2026-12-02 15:26' },
  { id: 3,  name: '吴志明', alias: '微信用户-7d8e', openid: 'oGHI789qrs',  letter: 'W', last_msg_at: '2026-12-02 11:32' },
  { id: 4,  name: '黄淑芬', alias: '微信用户-2f4a', openid: 'oJKL012tuv',  letter: 'H', last_msg_at: '2026-12-02 10:14' },
  { id: 5,  name: '冯敏',   alias: '微信用户-9b6c', openid: 'oMNO345wxy',  letter: 'F', last_msg_at: '2026-12-01 17:45' },
  { id: 6,  name: '高翔',   alias: '微信用户-5e7d', openid: 'oPQR678zab',  letter: 'G', last_msg_at: '2026-12-01 16:20' },
  { id: 7,  name: '林晓梅', alias: '微信用户-1a3b', openid: 'oSTU901cde',  letter: 'L', last_msg_at: '2026-12-01 14:05' },
  { id: 8,  name: '苏婷',   alias: '微信用户-4f9c', openid: 'oVWX234fgh',  letter: 'S', last_msg_at: '2026-12-01 11:30' },
  { id: 9,  name: '张伟豪', alias: '微信用户-8d2e', openid: 'oYZA567ijk',  letter: 'Z', last_msg_at: '2026-11-30 18:15' },
  { id: 10, name: '马小军', alias: '微信用户-6c4d', openid: 'oBCD890lmn',  letter: 'M', last_msg_at: '2026-11-30 10:40' },
  { id: 11, name: '邓志强', alias: '微信用户-3e8a', openid: 'oEFG123opq',  letter: 'D', last_msg_at: '2026-11-29 16:00' },
  { id: 12, name: '李伟',   alias: '微信用户-7b2f', openid: 'oHIJ456rst',  letter: 'L', last_msg_at: '2026-11-29 09:20' },
];

/* ========== 绑定关系存储（内存） ========== */
/* 初始绑定数据 —— 模拟已有绑定关系 */
const BINDINGS = {
  'oABC123xyz': [  // 何俊杰
    { partner_id: 3945, fullname: '佛山鑫铃汽车配件有限公司', level_name: 'A级', region: '华南', bind_remark: '该微信为该客户采购负责人', bind_time: '2026-12-02 14:30:15' },
    { partner_id: 3947, fullname: '广州鑫铃汽配连锁', level_name: 'A级', region: '华南', bind_remark: '老板微信', bind_time: '2026-12-01 09:15:00' },
  ],
  'oDEF456uvw': [  // 陈国斌
    { partner_id: 3946, fullname: '泉州市鑫铃贸易有限公司', level_name: 'B级', region: '华东', bind_remark: '', bind_time: '2026-12-02 10:00:00' },
    { partner_id: 3953, fullname: '泉州鑫铃-奔驰超豪专营', level_name: 'VIP', region: '华东', bind_remark: '超豪专项对接', bind_time: '2026-12-02 10:05:00' },
  ],
  'oGHI789qrs': [  // 吴志明
    { partner_id: 3947, fullname: '广州鑫铃汽配连锁', level_name: 'A级', region: '华南', bind_remark: '', bind_time: '2026-11-28 16:40:00' },
  ],
  'oPQR678zab': [  // 高翔
    { partner_id: 3952, fullname: '苏州鑫铃汽车维修', level_name: 'A级', region: '华东', bind_remark: '', bind_time: '2026-11-25 11:20:00' },
  ],
  'oVWX234fgh': [  // 苏婷
    { partner_id: 3954, fullname: '义乌鑫铃汽配件', level_name: 'A级', region: '华东', bind_remark: '义乌件对接人', bind_time: '2026-11-20 15:10:00' },
  ],
};

/* 时间格式化 */
function now() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
