/**
 * 全局配置
 * ------------------------------------------------------------------
 * 接入真实后端时只需改两处：
 *   1. BASE_URL  → 官网后端的 API 域名（须 HTTPS + 已备案，并加入小程序
 *                  后台「request 合法域名」，文件上传需加入「uploadFile 合法域名」）
 *   2. USE_MOCK  → false
 * 然后按 utils/api.js 顶部说明对齐接口路径即可，页面代码无需改动。
 * ------------------------------------------------------------------
 */
module.exports = {
  // TODO: 替换为官网现有后端 API 地址（同一域名同一端口，网页端/小程序端共用）
  BASE_URL: 'http://127.0.0.1:3000',

  // true = 本地演示模式（无需后端即可完整体验，数据存于本机 storage）
  // false = 调用真实后端
  USE_MOCK: true,

  /* ============ 礁区评估推理服务（AI 模块专用） ============
   * 由 Python FastAPI 提供：ai-service/scripts/serve_fusion.py
   * 启动：cd ai-service/scripts && python serve_fusion.py --host 0.0.0.0 --port 8000
   * 一次请求返回「礁区覆盖率 + 主要珊瑚属 + 底栖类别明细」。
   * 开发期指向本机即可（开发者工具 urlCheck 已关闭）；
   * 真机/发布需换成 HTTPS 已备案域名。
   */
  /* 评估服务地址候选表（按顺序探测，第一个 /health 通的就是它）
   *
   * 为什么不再靠 platform 判断：新版微信开发者工具里 `wx.getDeviceInfo().platform`
   * 返回的是 'windows'/'mac'（不再是 'devtools'），旧判断会把开发者工具误当成真机，
   * 于是用了写死的局域网 IP → 连不上 → 页面降级成"演示数据"。
   * 现在改为**运行时探测**：同源（网页版）→ 127.0.0.1（开发者工具）→ 局域网候选（真机）。
   * 换网络/换电脑后不用改代码：真机若都探测失败，可在小程序里覆盖（见 API_BASE_KEY）。
   */

  /* 与评估服务共享的访问令牌（服务端设了 CORAL_API_TOKEN 时才需要）
   *
   * 什么时候要填：服务部署在**不可信网络**（校园网 / 公共 Wi-Fi / VPN 网段 / 公网）时，
   * 服务端会要求写接口（图鉴维护）与推理接口带 Token；把同一个串填到这里，或运行时：
   *     wx.setStorageSync('coral_api_token', '你的串')
   * 优先级：storage > 本常量。留空 = 不带 Token，与"服务端未设 Token"的默认行为一致。
   */
  CORAL_API_TOKEN: (function pickApiToken() {
    try {
      var t = (typeof wx !== 'undefined' && wx.getStorageSync) ? wx.getStorageSync('coral_api_token') : ''
      if (t) return String(t)
    } catch (e) {}
    return ''
  })(),

  CORAL_API_CANDIDATES: (function buildCandidates() {
    var list = []
    // ① 用户手动覆盖（存 storage，优先级最高）
    try {
      var saved = wx.getStorageSync && wx.getStorageSync('coral_api_base')
      if (saved) list.push(String(saved).replace(/\/+$/, ''))
    } catch (e) {}
    // ② 网页版：与页面同源（服务同时托管网页与接口，永远正确）
    try {
      if (typeof location !== 'undefined' && location.origin &&
          location.origin.indexOf('http') === 0) {
        list.push(location.origin)
      }
    } catch (e) {}
    // ③ 开发者工具 / 本机浏览器
    list.push('http://127.0.0.1:8000')
    // ④ 真机：电脑局域网 IP 候选（换网络后把新 IP 加到这里，或在小程序里覆盖）
    //    ⚠️ 校园网/热点下的 IP 会变（本机已从 10.0.124.43 → 10.48.96.44 → 10.0.167.199 变过三次），
    //       所以这里保留多个候选，运行时逐个探测，第一个 /health 通的即为服务地址。
    //       真机若都探测失败：wx.setStorageSync('coral_api_base', 'http://新IP:8000') 覆盖即可。
    // 真机访问：手机与电脑同一 WiFi 时，在页面里填电脑局域网 IP，或
    // wx.setStorageSync('coral_api_base', 'http://电脑IP:8000') 覆盖（无需改代码）。
    // 去重
    var out = []
    for (var i = 0; i < list.length; i++) if (list[i] && out.indexOf(list[i]) < 0) out.push(list[i])
    return out
  })(),

  /* 兼容旧代码：给出"最可能正确"的那个（网页版=同源 / 开发者工具=127.0.0.1）。
   * 真正的调用请走 utils/api.js 的 resolveApiBase()（会按候选表探测并缓存）。 */
  CORAL_API: (function pickCoralApi() {
    var c = module.exports.CORAL_API_CANDIDATES || []
    return c[0] || 'http://127.0.0.1:8000'
  })(),

  // true  = 调用真实评估服务（需要 serve_fusion.py 在运行）
  // false = 直接使用本地演示数据
  USE_REAL_AI: true,

  /* 珊瑚图鉴数据库（科普页「珊瑚种类」的数据源）
   * true  = 从评估服务的 /corals 读 SQLite 图鉴库（可上传/自行维护，见 /admin.html）
   * false = 用 utils/mock.js 里的静态数组（24 条，离线兜底）
   * 连不上服务时会自动退回 mock（受 FALLBACK_TO_MOCK 控制），页面不会空。
   */
  USE_CORAL_DB: true,

  /* 真实服务不可用时是否自动降级到演示数据
   * true  = 连不上服务时显示演示结果（带「演示数据」标记），页面不会卡在报错
   * false = 连不上就直接报错，并提示如何启动服务
   * 建议：开发者本地用 true（方便演示），正式联调用 false（暴露问题）
   */
  FALLBACK_TO_MOCK: false,

  /* 默认评估点位：给一个**参考坐标**（西沙·永兴岛，中国南海），确保每次识别都能叠加
   * 气候热压力 / 修复优先级 / 投放建议研判——用户反馈"气候数据没了"正是旧版默认
   * lat/lon=null 导致前端不传坐标、后端不返回气候块。参考点≠用户真实位置，页面明确
   * 标注"参考点·可定位修改"；用户一旦「用我的位置」或「手填经纬度」，会覆盖并**记住**。 */
  DEFAULT_SITE: { lat: 20.2206, lon: 109.9167, name: '湛江·徐闻角尾乡修复区（参考点·可定位修改）' },

  /* 用户自定位 / 手填坐标的本地存储键（下次打开自动恢复，避免每次都要重新定位） */
  SITE_STORAGE_KEY: 'coral_custom_site_v1',

  /* 预设点位：留空 —— 由用户自己定位 / 手填经纬度（NOAA 实时查询支持全球任意坐标）。
   * 默认用上面的参考坐标保证气候研判可用；用户可随时定位覆盖。 */
  SITES: [],

  /* 坐标合法性范围（全球）：仅做经纬度数值校验，不限定具体海域；
   * 具体点位是否有 NOAA CRW 气候数据，由后端按格点返回 ok/不可用。 */
  GRID_BBOX: { latMin: -90, latMax: 90, lonMin: -180, lonMax: 180 },

  /* 评估年份：服务端常规档案 1985–2025（NOAA CRW 官方），2026 年由 Open-Meteo Marine
   * 日 SST 按 CRW 定义重算（页面会标注数据口径）。null = 跟随服务端最新可用年份。 */
  DEFAULT_YEAR: null,

  /* 快捷年份芯片 = 近五年（含当前年份 2026，最新在前）。 */
  YEARS: [2026, 2025, 2024, 2023, 2022],

  /* 全部可选年份（1985–2026，共 42 年，最新在前）—— 供「其他年份」选择器使用。 */
  ALL_YEARS: (function () {
    const a = []
    for (let y = 2026; y >= 1985; y--) a.push(y)
    return a
  })(),

  /* 月份选择（0=全年，1–12=指定月份）。NOAA 热压力可按月查询。 */
  MONTHS: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
  MONTH_LABELS: ['全年', '1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月'],

  // 账号体系：true=走服务端账号接口（serve_cloud /api/auth/*）；false=纯本地演示
  // 服务端连不上时自动降级到本地演示，保证无后端也能体验。
  USE_AUTH_SERVER: true,

  // 是否请求「环境数据 + 修复优先级」研判（需要服务端支持）
  USE_RESTORATION: true,

  // 识别超时（毫秒）。首次推理含模型预热，给宽松一些
  AI_TIMEOUT: 30000,

  /* 硬超时兜底（毫秒）：wx.uploadFile 的 timeout 在部分基础库/工具版本**不生效**，
   * 请求被域名校验拦下或网络黑洞时既不 success 也不 fail → 页面会永远停在「正在分析…」。
   * 到点强制给页面一个结果（超时错误；FALLBACK_TO_MOCK 为 true 时降级为演示数据并标注原因）。 */
  AI_HARD_TIMEOUT: 180000,   // 45s→180s：冷启动模型加载+推理可能超 45s，误报"超时未返回"

  // 本地存储键（token 与官网登录接口共用同一套账号体系）
  TOKEN_KEY: 'ls_token',
  USER_KEY: 'ls_user',

  /* 微信运动步数解密服务地址（小程序端 wx.getWeRunData 的 cloudID 解密接口）。
   * 留空时小程序端回落本地实时计步；网页端无微信运动数据通道（微信未对网页开放）。 */
  WERUN_DECRYPT_URL: '',

  VERSION: '2.3.0',

  // 客服邮箱
  SERVICE_EMAIL: '2302755015@qq.com',

  /* 客服电话（demo 里所有"联系客服/报名/下单咨询"统一走这里）
   * ⚠️ 正式版应改为后端下发，不要写死在客户端（公开仓库会被爬虫收集） */
  SERVICE_PHONE: '18936361581'
}
