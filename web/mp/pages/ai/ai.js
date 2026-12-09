/**
 * 礁区智能评估页
 * ------------------------------------------------------------------
 * 一次上传，三类结果：
 *   1. 礁区覆盖评估（语义分割）：活珊瑚 / 白化 / 死亡 / 藻类 / 沙砾 百分比
 *   2. 主要珊瑚属识别（在分割出的珊瑚区域上做属级分类）
 *   3. 主要底栖类别明细
 *
 * 数据来自融合推理服务（coral_ml/scripts/serve_fusion.py）：
 *   config.USE_REAL_AI = true  → 调用真实服务
 *   config.USE_REAL_AI = false → 使用本地演示数据（结构一致，便于无服务演示）
 *
 * 安全使用边界（已实测量化）：
 *   · 拍摄深度 ≤8m 时覆盖率估计误差 ≤2.2%；15m 以上浑浊水域显著失效
 *   · 页面固定展示使用边界与免责声明
 *   · 星地验证：模型估计 39.71% vs RCM 实地 39.56%
 */
const api = require('../../utils/api.js')

// 玄玑工作台入口：AI 页 hero 小卡片点击进入（不新开进程，复用评估服务轻量路由）
window.__mpGoXuanji = function () {
  try { wx.navigateTo({ url: '/pages/xuanji/xuanji' }) }
  catch (e) { wx.showToast({ title: '玄玑工作台暂不可用', icon: 'none' }) }
}

// 专业版入口（公众版结论卡按钮调用）：跳转到独立专业版界面（保育/修复/水族造景专用）
window.__mpStartProTrial = function () {
  try { wx.navigateTo({ url: '/pages/pro/pro' }) }
  catch (e) { wx.showToast({ title: '专业版页面暂不可用', icon: 'none' }) }
}
// 兼容旧调用名
window.__mpGoPro = window.__mpStartProTrial
const util = require('../../utils/util.js')
// ⚠️ 必须显式 require：此处曾漏掉，导致 startAnalysis 里 `config.DEFAULT_SITE` 抛
//    ReferenceError（同步抛出、promise 未建立），页面永远停在 loading 且不发请求。
//    回归闸门：node tools/check-modules.js
const config = require('../../utils/config.js')
const app = getApp()

/**
 * 历史记录存储键
 * ⚠️ 带版本号：结果结构从「种类+白化」改为「覆盖率+珊瑚属」后，
 *    旧记录缺少 alivePct/coralTotal 等字段，会渲染成空白。
 *    提升版本号可让旧记录自动失效，避免脏数据。
 */
const HKEY = 'coral_history_v2'
const HMAX = 20

const pageI18n = require('../../utils/page-i18n.js')

Page(pageI18n.wrap({
  // 玄玑工作台入口（模板 bindtap 直接绑定）
  goXuanji() {
    // v0.4 多模态：把本次识别结果（视觉工具链输出）随入口带入玄玑工作台，
    // 供证据总线抽取覆盖度/白化/属种/敌害证据，避免用户重复上传。
    try {
      const a = (typeof window !== 'undefined' && window.__lastAnalysis) || null
      if (a) wx.setStorageSync('XUANJI_LAST_ANALYSIS', a)
    } catch (e) {}
    window.__mpGoXuanji()
  },

  // 天敌预警独立画面入口（红色警告条内「查看完整天敌研判」）
  goCotsAlert() {
    try { wx.navigateTo({ url: '/pages/cots-alert/cots-alert' }) }
    catch (e) { wx.showToast({ title: '天敌预警页暂不可用', icon: 'none' }) }
  },

  data: {
    statusBarHeight: 20,
    state: 'upload',       // upload | preview | loading | result | error
    imgPath: '',
    savedImgPath: '',
    result: null,
    view: {},              // 预计算好的展示字段（WXML 不便做运算）
    errorMsg: '',
    imgFailed: false,     // 图片路径失效（临时文件被移动/清理）时的兜底标记
    history: [],
    errorDetail: '',   // 错误页技术细节（小字，默认折叠感）
    // 点位选择（通用：不再限定具体海域；不选点也能识别，选点才叠加气候研判）
    sites: config.SITES,
    siteIndex: 0,
    siteName: (config.SITES[0] && config.SITES[0].name) || config.DEFAULT_SITE.name,
    locating: false,
    version: config.VERSION,
    // 年份选择（环境卡片的"年度等级"随年份变化）
    years: config.YEARS,          // 快捷芯片
    allYears: config.ALL_YEARS,   // 「其他年份」选择器的完整列表（1985–2026，共 42 年）
    yearIndex: 0,
    year: config.YEARS[0],
    yearIsQuick: true,            // 当前年份是否在快捷芯片里（WXML 不能调 indexOf，先在 JS 算好）
    // 月份选择（NOAA 热压力可按月查询；0=全年）
    months: config.MONTHS,
    monthLabels: config.MONTH_LABELS,
    month: 0,
    // 场景选择（跨场景识别：auto 自动 / aquarium / reef / lab / pond）
    scenes: [
      { key: 'auto', label: '自动识别场景' },
      { key: 'aquarium', label: '水族缸/珊瑚缸' },
      { key: 'reef', label: '海区/水下' },
      { key: 'lab', label: '实验室/白光' },
      { key: 'pond', label: '养殖池/育苗' }
    ],
    sceneIndex: 0,
    // 第21轮：示例体验三分类（真实缩略图卡片，点选即载入对应场景识别）
    demoScenes: [
      { key: 'reef', name: '珊瑚种类识别', icon: '🪸', badge: '识别', desc: '健康礁盘 · 珊瑚与鱼群', img: '/mp/assets/img/demo-reef.jpg?v=20261202d' },
      { key: 'bleach', name: '白化评估', icon: '🩺', badge: '健康', desc: '白化鹿角珊瑚 · 五级分级', img: '/mp/assets/img/demo-bleach.jpg?v=20261202d' },
      { key: 'cots', name: '棘冠海星预警', icon: '🚨', badge: '天敌', desc: '珊瑚天敌 · 自动预警上报', img: '/mp/assets/img/demo-cots.jpg?v=20261202d' },
    ],
  },

  /* 统一设置年份：同步 yearIsQuick（决定"其他年份"那个芯片显示什么） */
  setYear(y) {
    const yy = Number(y)
    if (!yy) return
    this.setData({ year: yy, yearIsQuick: config.YEARS.indexOf(yy) !== -1 })
  },

  /* 把服务端返回的 availableYears 并入下拉列表（以实际数据为准；上次已选年份保留） */
  mergeAvailableYears(list) {
    if (!Array.isArray(list) || !list.length) return
    const ys = list.map(Number).filter((v) => v > 1900).sort((a, b) => b - a)
    if (!ys.length) return
    const same = ys.length === this.data.allYears.length &&
      ys.every((v, i) => v === this.data.allYears[i])
    if (!same) this.setData({ allYears: ys })
  },

  /* 当前使用的点位：定位点优先，否则用预设点，最后用参考点兜底（保证气候研判可用） */
  currentSite() {
    return this.data.customSite || this.data.sites[this.data.siteIndex] || config.DEFAULT_SITE
  },

  /* 统一应用并记住用户坐标：定位/手填都走这里，下次打开自动恢复。
   * 这样用户"自己定位经纬度"的结果不会丢，也不会退回无坐标导致气候研判消失。 */
  applySite(site, silent) {
    this.setData({ customSite: site, siteName: site.name })
    try { wx.setStorageSync(config.SITE_STORAGE_KEY, site) } catch (e) {}
    if (this.data.state === 'result' && this.data.imgPath) this.startAnalysis()
    else if (!silent) util.toast('已设置坐标：' + site.name)
  },

  /** 切换预设点位；已有结果时自动按新点位重跑，避免"卡片还是旧点位"的误解 */
  onSiteTap(e) {
    const idx = Number(e.currentTarget.dataset.index)
    const site = this.data.sites[idx]
    if (!site || idx === this.data.siteIndex) return
    this.setData({ siteIndex: idx, siteName: site.name, customSite: null })
    if (this.data.state === 'result' && this.data.imgPath) {
      this.startAnalysis()
    }
  },

  /** 点快捷年份芯片；已有结果时自动重跑，让"年度等级"立刻反映所选年份。
   *  用**年份值**判断选中（而不是下标），这样「其他年份」选择器选了 1998 时，
   *  快捷芯片里没有 1998 也不会误高亮。 */
  onYearTap(e) {
    const y = Number(e.currentTarget.dataset.year)
    if (!y || y === this.data.year) return
    this.setYear(y)
    if (this.data.state === 'result' && this.data.imgPath) {
      this.startAnalysis()
    }
  },

  /** 「其他年份」选择器：点击循环到下一个年份（网页版 picker 不可用，改为点按切换） */
  /** 「其他年份」选择器：点击跳到下一个年份（网页版 picker 不可用，改为点按切换）。
   *  当前是快捷年份时，一次点击直接落到第一个"非快捷"年份（如 2020），确保标签立即可见变化；
   *  之后逐年份循环（2020 → 2019 → … → 1985 → 2026 回到快捷态）。 */
  onYearPick() {
    const list = this.data.allYears || []
    if (!list.length) return
    const quick = config.YEARS
    const cur = Number(this.data.year)
    const idx = list.indexOf(cur)
    for (let n = 1; n <= list.length; n++) {
      const cand = Number(list[(idx + n) % list.length])
      if (!cand || cand === cur) continue
      if (quick.indexOf(cand) === -1) {
        this.setYear(cand)
        break
      }
    }
    if (this.data.state === 'result' && this.data.imgPath) this.startAnalysis()
  },

  /** 月份选择器：点击循环 0=全年 → 1…12 月（结果态切换时自动重算） */
  onMonthPick() {
    const m = (Number(this.data.month) + 1) % 13
    this.setData({ month: m })
    if (this.data.state === 'result' && this.data.imgPath) this.startAnalysis()
  },

  /** 场景选择器：点击循环 自动/缸内/海区/实验室/养殖 */
  onScenePick() {
    const n = this.data.scenes.length
    const i = (Number(this.data.sceneIndex) + 1) % n
    this.setData({ sceneIndex: i })
    if (this.data.state === 'result' && this.data.imgPath) this.startAnalysis()
  },

  /** 用定位作为点位；超出 NOAA 网格则提示（网格外后端会返回"无数据"） */
  useMyLocation() {
    const bb = config.GRID_BBOX
    if (this.data.locating) return
    this.setData({ locating: true })

    // ⚠️ 真机上 `wx.getLocation` 需满足两个前提，否则直接 fail：
    //   ① app.json 声明 `permission.scope.userLocation` 与 `requiredPrivateInfos: ["getLocation"]`（已声明）
    //   ② 用户已同意隐私授权 —— 新基础库需先调 `wx.requirePrivacyAuthorize`
    const locate = () => {
      wx.getLocation({
        type: 'gcj02',
        success: (res) => {
          const lat = Number(res.latitude)
          const lon = Number(res.longitude)
          const inside = lat >= bb.latMin && lat <= bb.latMax && lon >= bb.lonMin && lon <= bb.lonMax
          if (!inside) {
            this.setData({ locating: false })
            util.toast('定位坐标异常，请改用地图选点或手动输入经纬度')
            return
          }
          const site = { lat: lat, lon: lon, name: `我的位置 ${lat.toFixed(2)}N ${lon.toFixed(2)}E` }
          this.setData({ locating: false })
          this.applySite(site)
        },
        fail: () => {
          this.setData({ locating: false })
          util.toast('定位不可用（未授权或未开启），已保留当前点位')
        },
      })
    }

    if (typeof wx.requirePrivacyAuthorize === 'function') {
      wx.requirePrivacyAuthorize({
        success: locate,
        fail: () => {
          this.setData({ locating: false })
          util.toast('需先同意隐私授权（含定位用途说明）才能使用「我的位置」')
        },
      })
    } else {
      locate()
    }
  },

  /** 手填经纬度：浏览器 / 小程序通用，NOAA 实时查询支持全球任意坐标。
   *  H5 用 window.prompt；小程序端用 wx.showModal 无法输入，改为跳地图选点提示。 */
  onManualLocation() {
    const apply = (lat, lon) => {
      if (!isFinite(lat) || !isFinite(lon) || lat < -90 || lat > 90 || lon < -180 || lon > 180) {
        util.toast('经纬度不合法（纬度 -90~90，经度 -180~180）')
        return
      }
      const site = { lat: lat, lon: lon, name: `自定义 ${lat.toFixed(3)}°, ${lon.toFixed(3)}°` }
      this.applySite(site)
    }
    if (typeof window !== 'undefined' && typeof window.prompt === 'function') {
      const raw = window.prompt(
        '输入经纬度（纬度,经度），例如：18.210,109.500\nNOAA 实时数据覆盖全球任意坐标',
        (this.data.customSite && `${this.data.customSite.lat},${this.data.customSite.lon}`) || '18.210,109.500')
      if (!raw) return
      const parts = raw.split(/[,，\s]+/).filter(Boolean).map(Number)
      if (parts.length < 2) { util.toast('格式应为：纬度,经度'); return }
      apply(parts[0], parts[1])
    } else {
      // 小程序端：引导用户用地图选点（如可用），否则提示
      if (typeof wx.chooseLocation === 'function') {
        wx.chooseLocation({
          success: (r) => apply(Number(r.latitude), Number(r.longitude)),
          fail: () => util.toast('未选择位置'),
        })
      } else {
        util.toast('当前环境请改用「用我的位置」')
      }
    }
  },

  onLoad() {
    this.setData({
      statusBarHeight: (app.globalData && app.globalData.statusBarHeight) || 20
    })
    // 解析图鉴服务地址（礁栖动物卡的相对图片路径要补成绝对地址）
    api.resolveApiBase().then((b) => { this._apiBase = b }).catch(() => {})
    // 恢复用户上次定位/手填的坐标（保证气候研判每次都可用）
    try {
      const saved = wx.getStorageSync(config.SITE_STORAGE_KEY)
      if (saved && isFinite(saved.lat) && isFinite(saved.lon)) {
        this.setData({ customSite: saved, siteName: saved.name })
      }
    } catch (e) {}
    this.loadHistory()
  },

  onShow() {
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().setData({ selected: 3 })
    }
    // 兼容其它页面的跨 Tab 跳转参数（本页不再区分模式）
    if (app.globalData && app.globalData.pendingAiTab !== undefined) {
      delete app.globalData.pendingAiTab
    }
  },

  onHide() {
    // 离开页面时停止视频流监测定时器，避免后台空转
    try { if (window.VideoMonitor) window.VideoMonitor.stop() } catch (e) {}
  },
  onUnload() {
    try { if (window.VideoMonitor) window.VideoMonitor.stop() } catch (e) {}
  },

  /* ==================== 选图 ==================== */
  chooseImage() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      sizeType: ['compressed'],
      success: (res) => {
        const f = res.tempFiles && res.tempFiles[0]
        if (!f) return
        this.setData({ state: 'preview', imgPath: f.tempFilePath, result: null, errorMsg: '' })
      },
      fail: (err) => {
        // 用户主动取消不提示
        if (err && (err.errMsg || '').indexOf('cancel') === -1) {
          util.toast('选择图片失败，请检查相册/相机权限')
        }
      }
    })
  },

  resetUpload() {
    this.setData({ state: 'upload', imgPath: '', savedImgPath: '', result: null, errorMsg: '', imgFailed: false })
  },

  /* 示例图片一键体验：三类演示场景（data-type 区分）
   *   reef  → 健康礁盘（珊瑚种类识别）
   *   bleach→ 白化珊瑚群（白化评估）
   *   cots  → 棘冠海星特写（珊瑚天敌预警 + 自动上报演示） */
  useDemoImage(e) {
    const type = (e && e.currentTarget && e.currentTarget.dataset.type) || 'reef'
    const map = {
      reef: '/mp/assets/img/demo-reef.jpg',
      bleach: '/mp/assets/img/demo-bleach.jpg',
      cots: '/mp/assets/img/demo-cots.jpg'
    }
    const url = api.absImage(map[type] + '?v=20261202d')
    if (!url) { util.toast('示例图暂不可用'); return }
    this.setData({ state: 'preview', imgPath: url, result: null, errorMsg: '', imgFailed: false })
  },

  /* 视频流 AI 实时监测示例：模拟摄像头/视频流接入 → 检测框实时跟踪 + 分析结果逐帧刷新。
   * 视频为真实水下影像（已裁水印），框与结果为可视化演示，界面显式标注「演示」。 */
  useDemoVideo() {
    const url = '/video/reef-live.mp4?v=20261204p'
    this.setData({ state: 'video', videoSrc: url, errorMsg: '' })
    // 等模板渲染出 video 节点后再启动监测
    const self = this
    let tries = 0
    const boot = () => {
      const wrap = document.getElementById('vm-wrap')
      const video = document.getElementById('vm-video')
      const panel = document.getElementById('vm-panel')
      const VM = window.VideoMonitor
      if (wrap && video && panel && VM) {
        VM.start(wrap, video, panel)
      } else if (tries++ < 30) {
        setTimeout(boot, 100)
      }
    }
    setTimeout(boot, 60)
  },

  stopDemoVideo() {
    if (window.VideoMonitor) window.VideoMonitor.stop()
    this.setData({ state: 'upload', videoSrc: '' })
  },

  /** 图片路径失效时的兜底（历史记录里可能存着上个会话的临时路径）：
   *  DevTools 的临时目录端口每次会话都会变，旧路径必然 404 —— 显示占位而不是裂图。 */
  onImgError() {
    if (!this.data.imgFailed) this.setData({ imgFailed: true })
  },

  onHistoryImgError(e) {
    const id = e.currentTarget.dataset.id
    this.setData({
      history: this.data.history.map((h) => (h.id === id ? Object.assign({}, h, { img: '' }) : h)),
    })
  },

  /* 把接口结果转成视图字段（百分比等） */
  /* 环境数据视图（NOAA 海表热压力）
   * dep = 后端同一次返回里的 deployment（42 年历史热压力档案），无需额外请求。
   * ⚠️ 卡片展示的是**年度等级**（该年 DHW 峰值对应的 BAA），不是实时状态，
   *    因此补一行"该点位历史"与"建议避开月份"，避免把单年等级误读为常态。 */
  buildClimateView(cl, dep) {
    if (!cl || !cl.ok) return null
    const lvl = cl.baa >= 3 ? 'danger' : cl.baa === 2 ? 'warn' : 'ok'
    const d = dep && dep.ok ? dep : null
    const alertYears = (d && d.alertYears) || []
    const severeYears = (d && d.severeYears) || []
    const avoid = (d && d.avoidMonths) || []
    const monthTxt = (arr) => arr.map((m) => m + ' 月').join('、')
    return {
      year: cl.year,
      gridLat: cl.gridCell && cl.gridCell.lat,
      gridLon: cl.gridCell && cl.gridCell.lon,
      dhwMax: cl.dhwMax,
      baa: cl.baa,
      baaLabel: cl.baaLabel,
      level: lvl,
      daysGe4: cl.daysDhwGe4,
      daysGe8: cl.daysDhwGe8,
      // —— 年度等级口径提示 + 42 年历史（来自同一响应的 deployment）——
      hasHistory: !!d,
      siteName: this.data.siteName || config.DEFAULT_SITE.name,
      historyYears: d ? d.nYears : 0,
      historyText: d ? `${(d.alertYears || []).length} 年达警戒`
        + (alertYears.length ? `（${alertYears.join('、')}）` : '') : '暂无该点位长期档案，以当期 NOAA 实时数据为准',
      severeText: severeYears.length ? `${severeYears.length} 年达严重档（${severeYears.join('、')}）` : '',
      avoidText: avoid.length ? monthTxt(avoid)
        : (d ? '无特定规避月份（全年热压力较均衡）' : '暂无长档案，按当期预警动态评估'),
      avoidNote: d && d.riskLevel === 'high' ? '该点位历史上反复发生白化，不建议投放' : '',
      anomalyNote: cl.anomalyNote || cl.summary || '',
      verdict: cl.verdict || (cl.baaLabel ? `${cl.baaLabel}：需持续关注热压力变化` : ''),
      peakDate: cl.peakDate || (cl.peakMonth ? `${cl.year}-0${cl.peakMonth}`.slice(0, 7) : ''),
      source: cl.source || ''
    }
  },

  /* 综合研判视图（修复优先级 + 苗投放建议） */
  buildRestorationView(r, ag) {
    /* 综合研判·修复优先级：统一口径版。
     * 数据源优先级：Agent 编排的 priority（与顶部 Agent 研判卡同源，分数/因子逐位一致）
     *            → 旧版 assess_restoration 形状（无 agent 数据时回退）。 */
    const FACT = {
      bleaching: { name: '白化压力', color: '#E53935' },
      vulnerability: { name: '气候脆弱性', color: '#3D87D6' },
      germplasm: { name: '种质抗逆性', color: '#43A047' },
      accessibility: { name: '管护可达性', color: '#8E24AA' }
    }
    const p = (ag && ag.priority) || null
    if (p && p.score != null && p.available !== false) {
      let bars = []
      // v2 六维因子（数组，带权重/证据/来源）
      if (Array.isArray(p.factorBars) && p.factorBars.length) {
        bars = p.factorBars.map((f, i) => ({
          key: (p.factors && p.factors[i] && p.factors[i].name) || f.name,
          name: f.name,
          color: f.color || '#3D87D6',
          pct: Math.round(Number(f.pct)),
          detail: (p.factors && p.factors[i] && p.factors[i].evidence) || '',
          weight: p.factors && p.factors[i] ? p.factors[i].weight : null,
          source: p.factors && p.factors[i] ? p.factors[i].source : ''
        }))
      } else {
        // 旧版/agent 因子对象
        bars = Object.keys(p.factors || {})
          .filter((k) => FACT[k] && p.factors[k] && p.factors[k].score != null)
          .map((k) => ({
            key: k,
            name: FACT[k].name,
            color: FACT[k].color,
            pct: Math.round(Number(p.factors[k].score)),
            detail: p.factors[k].detail || ''
          }))
      }
      const report = (ag && ag.report) || (r && r.report) || ''
      return {
        priority: Math.round(Number(p.score)),
        gradeLabel: p.gradeLabel || p.label || '',
        grade: p.grade || (p.label === '高' ? 'high' : p.label === '中' ? 'medium' : 'low'),
        factorBars: bars,
        actions: (p.actions || []).map((a) => String(a).replace(/\*\*/g, '')),
        report: report,
        reasoning: p.reasoning || p.reason || (r && r.reasoning) || '',
        evidence: Array.isArray(p.evidence) ? p.evidence : [],
        expertOpinion: p.expertOpinion || '',
        dominantSpecies: p.dominantSpecies || null,
        model: p.model || '',
        hasReport: !!(report && report.length > 40)
      }
    }
    // —— 旧形状回退（极早期无 Agent 编排的响应）——
    if (!r || (!r.ok && r.score == null)) return null
    const legacyBars = [
      { key: 'recovery', name: '恢复潜力', color: '#26A69A', pct: Math.round(Number(r.recovery && r.recovery.score) || 0) },
      { key: 'urgency', name: '修复紧迫度', color: '#E53935', pct: Math.round(Number(r.urgency && r.urgency.score) || 0) },
      { key: 'seedling', name: '苗投放适宜性', color: '#3D87D6', pct: Math.round(Number(r.seedlingSuitability) || 0) }
    ]
    return {
      priority: Math.round(Number(r.priority != null ? r.priority : r.score || 0)),
      gradeLabel: r.gradeLabel || r.label || '',
      grade: r.grade || 'medium',
      factorBars: legacyBars,
      actions: (r.actions || []).map((a) => String(a).replace(/\*\*/g, '')),
      report: r.report || '',
      reasoning: r.reasoning || '',
      disclaimer: r.disclaimer || '',
      hasReport: !!(r.report && r.report.length > 40)
    }
  },

  buildView(res) {
    const c = res.cover || {}
    const cr = res.coralRegion || {}
    const toPct = (v) => Math.round((Number(v) || 0) * 1000) / 10

    // 功能群占比条（按保育关注度排序）
    const GROUPS = [
      { key: 'alivePct', name: '活珊瑚', cls: 'alive' },
      { key: 'bleachedPct', name: '白化珊瑚', cls: 'bleached' },
      { key: 'deadPct', name: '死亡珊瑚', cls: 'dead' },
      { key: 'algaePct', name: '藻类覆盖', cls: 'algae' },
      { key: 'substratePct', name: '沙砾底质', cls: 'substrate' }
    ]
    let groupBars = GROUPS.map((g) => ({
      key: g.key,
      name: g.name,
      cls: g.cls,
      pct: toPct(c[g.key]),
      raw: Number(c[g.key]) || 0
    }))

    // 珊瑚属识别（来自分割掩膜裁剪区域）
    const genusTop = (cr.top || []).map((t) => ({
      genus: t.genus,
      pct: toPct(t.confidence)
    }))

    const bleachingShare = toPct(c.bleachingShareOfCoral)
    const coralTotal = toPct(c.coralTotalPct)
    let bleachShareSynced = bleachingShare

    // 拍摄条件自检：超出适用边界时，覆盖率数字不可信，页面必须显著提示
    const q = res.captureQuality || {}
    const quality = {
      level: q.level || 'unknown',
      usable: q.usable !== false,
      contrast: q.contrast != null ? Math.round(q.contrast * 10000) / 10000 : null,
      message: q.message || '',
      // 阈值由服务端下发（避免前端写死后与实际标定值失配）
      goodContrast: (q.thresholds && q.thresholds.goodContrast) != null
        ? q.thresholds.goodContrast : 0.0306
    }

    // 白化状态：来自**分类模型**（不是分割模型的 bleachedPct —— 后者经实测跨域无效）
    const bl = res.bleaching || null
    // P16 共识弃权：服务端跑第二个白化模型；两模型一致才判定，不一致则提示人工复核。
    // 实测该策略在 4 个测试集上都优于任一单模型（宏 F1 +0.02~0.07）。
    const cs = (bl && bl.consensus) || null
    let bleachView = bl ? {
      label: bl.label || '',
      labelCn: bl.labelCn || '',
      verdictMain: bl.labelCn || '',   // 有健康构成时会被五级判定覆盖（如"重度白化（完全白化为主）"）
      pct: Math.round((Number(bl.confidence) || 0) * 1000) / 10,
      reliable: bl.reliable !== false,
      model: ({ 'noaa-bleach-2class': 'NOAA 微调 ViT', 'open:beit-bleach-3class': '共识校验模型' })[bl.model] || String(bl.model || '').replace(/^trained:/, ''),
      hasConsensus: !!cs,
      severity: (cs && cs.severity) || '',        // agree | review | note
      review: !!(cs && (cs.severity ? cs.severity === 'review' : cs.review)),
      note: !!(cs && cs.severity === 'note'),
      agree: !!(cs && cs.agree),
      reviewText: (cs && cs.reason) || '',
      altLabelCn: (bl && bl.altLabelCn) || '',
      altPct: Math.round((Number(bl && bl.altConfidence) || 0) * 1000) / 10,
      probs: Object.keys(bl.probabilities || {}).map((k) => ({
        key: k,
        name: ({ bleached: '白化', healthy: '健康', dead: '死亡' })[k.toLowerCase()] || k,
        pct: Math.round((Number(bl.probabilities[k]) || 0) * 1000) / 10
      })).sort((a, b) => b.pct - a.pct)
    } : null

    // —— 原页面卡片与 Agent 研判同步 ——
    // 覆盖卡/白化卡原先分别用「分割像素口径」与「分类模型置信度」，两套口径并列会互相矛盾
    // （如活珊瑚 90%+ 白化 0% 与 白化 52% 同时出现）。现在统一改用 Agent 融合的
    // healthComposition（分割空间底图 + 白化分类器 + 热压力推导的珊瑚健康构成），
    // 让原页面卡片与顶部 Agent 研判卡完全同源。
    let compositionSynced = false
    let bleachPctOfImage = 0
    let algaeZeroNote = ''
    const hcAg = (res.agent && res.agent.healthComposition) || null
    if (hcAg && Array.isArray(hcAg.components) && hcAg.components.length) {
      const comp = {}
      hcAg.components.forEach((x) => { comp[x.key] = x })
      const gImg = (k) => Math.round(Number((comp[k] && comp[k].pct) || 0) * 10) / 10   // 画面占比 %
      const gShare = (k) => Math.round(Number((comp[k] && comp[k].share) || 0) * 1000) / 10 // 占珊瑚内部 %
      bleachPctOfImage = Math.round((gImg('partial') + gImg('complete')) * 10) / 10
      // 藻类/其他：分割真实输出。未检出时如实显示 0 并注明，而不是让行凭空消失
      const algaeImg = Math.round(toPct(c.algaePct) * 10) / 10
      const seagrassImg = toPct(c.seagrassPct)
      const knownSum = bleachPctOfImage + gImg('healthy') + gImg('dead')
        + algaeImg + toPct(c.substratePct) + seagrassImg
      const otherImg = Math.round(Math.max(0, 100 - knownSum) * 10) / 10
      if (algaeImg < 0.05 && otherImg < 0.05) {
        algaeZeroNote = '本图未检出藻类像素（近距珊瑚特写常见）；远景观测通常可见藻类覆盖'
      }
      // 覆盖卡：健康活珊瑚/白化/死亡来自健康构成（画面占比），藻类/底质/其他来自分割
      groupBars = [
        { key: 'alivePct', name: '健康活珊瑚', cls: 'alive', pct: gImg('healthy'), raw: gImg('healthy') / 100 },
        { key: 'bleachedPct', name: '白化珊瑚', cls: 'bleached', pct: bleachPctOfImage, raw: bleachPctOfImage / 100 },
        { key: 'deadPct', name: '死亡珊瑚', cls: 'dead', pct: gImg('dead'), raw: gImg('dead') / 100 },
        { key: 'algaePct', name: '藻类覆盖', cls: 'algae', pct: algaeImg, raw: algaeImg / 100 },
        { key: 'substratePct', name: '沙砾底质', cls: 'substrate', pct: toPct(c.substratePct), raw: Number(c.substratePct) || 0 },
        { key: 'otherPct', name: '鱼类/其他', cls: 'other', pct: otherImg, raw: otherImg / 100 }
      ]
      // 白化卡：占比条改为珊瑚内部健康构成四分（与 Agent 研判同口径），
      // 最终判定按官方五级分级呈现（健康/轻度/中度/重度/死亡 + 主导状态）
      if (bleachView) {
        bleachView.probs = ['healthy', 'partial', 'complete', 'dead'].map((k) => ({
          key: k,
          name: (comp[k] && comp[k].name) || k,
          pct: gShare(k)
        }))
        const vd = hcAg.verdict || {}
        const pl = hcAg.plausibility || {}
        bleachView.verdictMain = vd.grade
          ? `${vd.grade}（${(vd.dominant || '').replace(/为主$/, '')}为主）`
          : (bleachView.labelCn || '')
        bleachView.verdictText = vd.text || ''
        bleachView.verdictStandard = vd.standard || ''
        bleachView.deadExplain = pl.explain || ''
        bleachView.deadNote = pl.ok ? (pl.note || '') : `⚠️ ${pl.note || '死亡占比与白化程度不一致，建议复核'}`
        bleachView.compositionSynced = true
      }
      // 「占珊瑚的白化比例」汇总行同步
      bleachShareSynced = Math.round((gShare('partial') + gShare('complete')) * 10) / 10
      compositionSynced = true
    }

    // —— 珊瑚种类研判卡（属卡下方）：种级 top-1 + top-3 候选，与属卡同属"珊瑚判断" ——
    // 天敌画面（棘冠海星）：珊瑚种级结论不适用，禁止把海星误报成珊瑚种名。
    const cotsSuppress = !!res.cotsSuppressSpecies
    let speciesView = null
    const lite = (res.agent && res.agent.speciesLite) || null
    const spFull = (res.agent && res.agent.species) || null
    if (lite && lite.nameCn) {
      speciesView = {
        nameCn: lite.nameCn,
        scientificName: lite.scientificName || '',
        genus: lite.genus || '',
        confPct: lite.confidencePct != null ? lite.confidencePct : '',
        confText: lite.confidenceText || '',
        reliable: lite.reliable !== false,
        note: lite.note || '',
        top3: (lite.top3 || []).map((s, i) => ({
          name: s.nameCn || s.scientificName || '',
          sci: s.scientificName || '',
          pct: Math.round((Number(s.confidence) || 0) * 1000) / 10,
          rank: i + 1
        })).filter((s) => s.pct > 0.05)
      }
    } else if (spFull && spFull.top1) {
      const t1 = spFull.top1
      speciesView = {
        nameCn: t1.nameCn || t1.scientificName || '',
        scientificName: t1.scientificName || '',
        genus: t1.genus || '',
        confPct: Math.round((Number(t1.displayConfidence) || 0) * 1000) / 10,
        confText: spFull.certainty === 'high' ? '较高' : spFull.certainty === 'medium' ? '中等' : '一般，建议复核',
        reliable: spFull.reliable !== false,
        note: t1.note || '',
        top3: (spFull.top5 || []).slice(0, 3).map((s, i) => ({
          name: s.nameCn || s.scientificName || '',
          sci: s.scientificName || '',
          pct: Math.round((Number(s.displayConfidence) || 0) * 1000) / 10,
          rank: i + 1
        })).filter((s) => s.pct > 0.05)
      }
    }

    // 天敌画面：把珊瑚种级卡改成明确的「不适用」提示，不再显示误导性的种名
    if (cotsSuppress && speciesView) {
      speciesView = {
        nameCn: '珊瑚种类识别不适用',
        scientificName: '',
        genus: '',
        confPct: '',
        confText: '天敌画面',
        reliable: false,
        note: '本图主体为珊瑚天敌（棘冠海星），珊瑚种级判定不适用；请以上方红色天敌警告为准。',
        top3: []
      }
    }

    return {
      groupBars,
      algaeZeroNote,
      coralTotal,
      cotsSuppress,
      bleachingShare: bleachShareSynced,
      bleachView,
      compositionSynced,
      hasBleach: !!bleachView,
      genusTop,
      hasGenus: genusTop.length > 0,
      genusUnreliable: !!(cr && cr.reliable === false),
      speciesView,
      hasSpecies: !!(speciesView && speciesView.nameCn),
      // 本次识别用的点位与前端版本（便于确认"跑的是哪版代码/哪个点位"）
      siteName: this.data.siteName || config.DEFAULT_SITE.name,
      version: config.VERSION,
      quality,
      qualityWarn: quality.level === 'warn',
      qualityPoor: quality.level === 'poor',
      // 服务不可用时的降级标记（不冒充真实结果）
      isDemo: !!res.isDemo,
      demoReason: res.demoReason || '',
      topClasses: (res.topClasses || []).slice(0, 5).map((t) => ({
        name: t.name, pct: toPct(t.pct)
      })),
      // 白化占比 > 10% 时给出提示（阈值可按项目口径调整；同步口径用健康构成的白化画面占比）
      bleachAlert: (compositionSynced ? bleachPctOfImage : Number(c.bleachingShareOfCoral || 0) * 100) > 10,
      inferenceMs: res.inferenceMs || 0,
        // 环境数据（NOAA 海表热压力）
        climate: this.buildClimateView(res.climate, res.deployment),
        // 综合研判（修复优先级 + 苗投放建议 + 保育报告）——与 Agent 研判同源
        restoration: this.buildRestorationView(res.restoration, res.agent),
        // 礁栖动物识别（第12轮：礁栖鱼类 + 底栖动物独立探针）
        fauna: this.buildFaunaView(res.fauna),
        // 全图多目标检测（第18轮：彩色框 + 框内种属细分 + 中文摘要）
        multiTargets: this.buildMultiView(res.multiTargets),
        // 珊瑚天敌警告（第19轮：棘冠海星命中 → 红色警告条；服务端命中时已自动写入监测库）
        predatorAlert: res.predatorAlert || null
    }
  },

  /* ==================== 全图多目标检测卡 ====================
   * YOLO-World 一图多目标（珊瑚/鱼/海葵/海胆等）彩色框标注，
   * 每框接细分类探针（珊瑚 v7 / 鱼类 fauna），服务端合成标注图。 */
  buildMultiView(mt) {
    mt = mt || {}
    const has = Array.isArray(mt.detections) && mt.detections.length > 0
    const zh = { 'hard coral': '硬珊瑚', 'soft coral': '软珊瑚', fish: '鱼类',
      'sea anemone': '海葵', 'sea urchin': '海胆', starfish: '海星',
      sponge: '海绵', jellyfish: '水母', 'sea cucumber': '海参', clam: '贝类',
      'crown-of-thorns starfish': '棘冠海星·珊瑚天敌' }
    const colors = ['#e67e22', '#c7449b', '#2ecc71', '#f1c40f', '#3498db',
      '#1abc9c', '#9b59b6', '#ecf0f1', '#95a5a6', '#d64569', '#c0392b']
    const dets = has ? mt.detections.slice(0, 8).map((d) => ({
      label: (d.coralType || d.displayName || zh[d.clsName] || d.clsName || '目标') +
        (d.speciesCn ? ' · ' + d.speciesCn : (d.speciesName ? ' · ' + d.speciesName : '')),
      conf: Math.round((d.conf || 0) * 1000) / 10,
      color: colors[(d.clsIdx || 0) % colors.length]
    })) : []
    return {
      available: has,
      hasResult: !!mt.detections,
      error: mt.error || '',
      img: mt.annotatedUrl ? this.absImg(mt.annotatedUrl) : '',
      summaryText: (mt.summary && mt.summary.text) || '',
      dets,
      timingMs: mt.timingMs || 0
    }
  },

  /* ==================== 礁栖动物识别卡 ====================
   * 与珊瑚识别并行：同一张图由独立 fauna 探针识别鱼类/底栖动物。
   * 珊瑚闸门拒绝但动物强命中时，服务端也会给出动物结论（res.isCoral === false）。 */
  buildFaunaView(fa) {
    fa = fa || {}
    const t1 = fa.top1 || {}
    const more = (fa.candidates || []).slice(1, 4).map((c) => ({
      nameCn: c.nameCn || c.scientificName,
      scientificName: c.scientificName,
      pct: Math.round((c.confidence || 0) * 1000) / 10
    }))
    const img = (t1.imgUrl || '') ? api.absImage(t1.imgUrl) : ''
    return {
      top1: {
        nameCn: t1.nameCn || '',
        scientificName: t1.scientificName || '',
        family: t1.family || '',
        group: t1.group || '',
        confPct: Math.round((t1.confidence || 0) * 1000) / 10
      },
      img,
      more,
      note: fa.note || (fa.reliable === false && t1.nameCn ? '把握度较低，仅供参考' : '')
    }
  },

  absImg(u) {
    if (!u) return ''
    if (/^(https?:)?\/\//.test(u) || String(u).indexOf('data:') === 0) return u
    const base = (this._apiBase || '')
    return base + u
  },

  /* ==================== Agent 智能研判结论卡 ====================
   * 后端 /analyze 已升级为 Agent 编排，响应附带 agent 扩展块
   * （种级 top-1 / DHW 热压力 / 投放优先级 / 中英报告 / 工具 trace）。
   * 这里把结论注入结果页顶部，让"最可能是哪一种珊瑚"一眼可见。 */
  renderAgentCard(res) {
    const ag = res && res.agent
    // 注入是异步的：等运行时把结果态模板渲染出 DOM 再插（找不到锚点重试）
    const tries = [80, 300, 800]
    const inject = () => {
      const host = document.querySelector('.coral-page') || document.getElementById('page-host')
      if (!host) return false
      // 结果态才注入；旧结果先清掉
      const old = document.getElementById('mp-agent-card')
      if (old) old.remove()
      // 注入锚点：优先放在「换一张图」按钮之后（照片→换图按钮→Agent研判），
      // 老模板没有该按钮时回退到 res-photo，保证兼容。
      const anchor = host.querySelector('.res-rechoose') || host.querySelector('.res-photo')
      if (!anchor) return false
      const wrap = document.createElement('div')
      wrap.id = 'mp-agent-card'
      wrap.innerHTML = this.buildAgentCardHtml(ag, res)
      anchor.insertAdjacentElement('afterend', wrap)
      return true
    }
    tries.forEach((t) => setTimeout(() => { if (document.getElementById('mp-agent-card')) return; inject() }, t))
  },

  buildAgentCardHtml(ag, res) {
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
    const pct = (v, d) => (Number(v) || 0).toFixed(d == null ? 0 : d) + '%'
    if (!ag) {
      return '<div style="margin:10px 0;padding:12px 14px;border-radius:14px;background:#f5f7fa;color:#6b7f8f;font-size:13px">🤖 Agent 编排未启用（本次为旧管线结果）</div>'
    }
    // —— 公众版：轻量化科普结论 + 专业版试用引导 ——
    if (ag.tier === 'public' && ag.speciesLite) {
      const lite = ag.speciesLite
      const cl = ag.climateLite || {}
      const pl = ag.priorityLite || {}
      // 第一版能力回归：公众版也拿到气候韧性 / NOAA 热压力 / 修复优先级数字
      const rs = ag.resilience || {}
      const thPub = ag.thermal || {}
      const fcPub = thPub.forecast || {}
      const priPub = ag.priority || {}
      const dhw = Number(fcPub.dhwMax) || 0
      const isProUser = api.isPro && api.isPro()
      const days = isProUser ? 365 : ((api.trialDaysLeft && api.trialDaysLeft()) || 0)
      const driverRows = Object.keys(rs.drivers || {}).map((k) => {
        const nm = ({ heat: '热压力', bleach: '白化程度', urgency: '修复紧迫', history: '历史白化' })[k] || k
        const v = Number(rs.drivers[k]) || 0
        return `<div style="display:flex;align-items:center;gap:6px;font-size:10.5px;color:#5a6b7b">
          <span style="width:54px;flex:none">${nm}</span>
          <span style="flex:1;height:6px;background:#fff;border-radius:3px;overflow:hidden;display:block"><span style="display:block;height:100%;width:${Math.min(100, v / 40 * 100)}%;background:#3D87D6"></span></span>
          <span style="width:30px;text-align:right">-${v}</span>
        </div>`
      }).join('')
      let dhwBarsHtml = ''
      const seriesPub = ((fcPub.history || {}).series) || []
      if (seriesPub.length) {
        const bars = seriesPub.slice(-4).map((r) => {
          const v = Number(r.dhwMax) || 0
          const h = Math.min(100, v / 10 * 100)
          const c = v >= 8 ? '#c62828' : v >= 4 ? '#b0741a' : '#6FB0E4'
          return `<div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:2px">
            <div style="width:70%;height:28px;display:flex;align-items:flex-end"><div style="width:100%;height:${Math.max(6, h)}%;background:${c};border-radius:3px 3px 0 0"></div></div>
            <div style="font-size:9px;color:#8a99a8">${esc(String(r.year || ''))}</div>
          </div>`
        }).join('')
        dhwBarsHtml = `<div style="margin-top:5px;font-size:9.5px;color:#8a99a8">逐年 DHW 对比</div><div style="display:flex;gap:6px;margin-top:2px">${bars}</div>`
      }
      const actionsPub = (priPub.actions || []).slice(0, 3)
        .map((a) => `<div style="font-size:11px;color:#33475b;line-height:1.6">• ${esc(String(a).replace(/\*\*/g, ''))}</div>`).join('')
      const pScore = priPub.score != null ? Math.round(Number(priPub.score)) : null
      const pLabel = priPub.label || pl.level || '—'
      const tierBadge = isProUser
        ? `<span style="font-size:10px;padding:3px 8px;border-radius:10px;background:linear-gradient(135deg,#2E6EAE,#3D87D6);color:#fff;font-weight:600">🛡 专业版</span>`
        : (days > 0
          ? `<span style="font-size:10px;padding:3px 8px;border-radius:10px;background:#3D87D6;color:#fff;font-weight:600">专业版试用 · 剩 ${days} 天</span>`
          : `<span style="font-size:10px;padding:3px 8px;border-radius:10px;background:#eef2f6;color:#5a6b7b;font-weight:600">公众版</span>`)
      // —— 健康构成可视化（活/部分白化/完全白化/死亡，四项自洽=100%）——
      const hc = ag.healthComposition || {}
      let healthHtml = ''
      if (hc.components && hc.components.length) {
        const seg = hc.components.map((c) => {
          const sh = (Number(c.share) || 0) * 100
          return `<div style="flex:${Math.max(sh,0.5)};background:${c.color};height:100%" title="${esc(c.name)} ${sh.toFixed(0)}%"></div>`
        }).join('')
        const legend = hc.components.map((c) => {
          const sh = ((Number(c.share) || 0) * 100).toFixed(0)
          const pc = (Number(c.pct) || 0).toFixed(1)
          return `<div style="display:flex;align-items:center;gap:5px;font-size:10.5px;color:#33475b">
            <span style="width:9px;height:9px;border-radius:2px;background:${c.color};flex:none"></span>
            <span style="flex:1">${esc(c.name)}</span>
            <span style="font-weight:700;color:#12233f">${sh}%</span>
            <span style="color:#8a99a8;width:42px;text-align:right">${pc}%</span>
          </div>`
        }).join('')
        const bg2 = ag.bleachGrade || {}
        const gradeTag = bg2.level ? `<span style="font-size:10px;padding:2px 8px;border-radius:9px;background:${bg2.color || '#eef2f6'};color:#fff;font-weight:600">白化分级：${esc(bg2.level)}</span>` : ''
        const vdLine = (hc.verdict && hc.verdict.text)
          ? `<div style="margin-top:8px;font-size:10.5px;font-weight:600;color:#2E6EAE;background:rgba(61,135,214,0.07);border-left:3px solid #3D87D6;border-radius:0 8px 8px 0;padding:6px 8px;line-height:1.6">${esc(hc.verdict.text)}</div>` : ''
        healthHtml = `
        <div style="margin-top:9px;padding:10px 12px;border-radius:12px;background:#f5f8fb;border:1px solid #e8eef5">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:7px">
            <div style="font-size:12px;font-weight:700;color:#12233f">🪸 珊瑚健康构成</div>
            ${gradeTag}
          </div>
          <div style="display:flex;height:14px;border-radius:7px;overflow:hidden;background:#eef2f6">${seg}</div>
          <div style="display:flex;flex-direction:column;gap:4px;margin-top:8px">${legend}</div>
          ${vdLine}
          <div style="margin-top:7px;font-size:9.5px;color:#8a99a8;line-height:1.5">占比为珊瑚内部构成（四项合计 100%）；右侧为占画面比例。${esc(hc.note || '')}</div>
        </div>`
      }
      // —— 个体计数 + 说明（珊瑚掩膜连通域，可在原图上逐个核对）——
      let countHtml2 = ''
      const cc2 = res.coralCount || {}
      if (cc2.count != null) {
        const cc2Unc = cc2.uncertain === true
        countHtml2 = `
        <div style="margin-top:9px;padding:10px 12px;border-radius:12px;background:#fff;border:1px solid #e8eef5">
          <div style="display:flex;align-items:center;justify-content:space-between">
            <div style="font-size:12px;font-weight:700;color:#12233f">🔢 珊瑚个体计数${cc2Unc ? '（丛生折算）' : ''}</div>
            <div style="font-size:15px;font-weight:800;color:#3D87D6">${cc2Unc ? '约 ' : ''}${Number(cc2.count)} 株</div>
          </div>
          <div style="margin-top:5px;font-size:10px;color:#8a99a8;line-height:1.6">${esc(cc2.note || '珊瑚掩膜逐株计数：每个峰值框出一株个体，分枝/丛生连片按株径拆分')} · 耗时 ${Math.round(cc2.elapsedMs || 0)} ms</div>
          ${cc2.overlayUrl ? `<img src="${cc2.overlayUrl}" style="display:block;width:100%;margin-top:7px;border-radius:9px;border:1px solid #e8eef5" mode="widthFix">` : ''}
          <div style="margin-top:5px;font-size:10px;color:#8a99a8">${cc2Unc ? '红框 = 珊瑚丛团块范围（株间边界不可分，株数为折算约值）' : '红框 = 检出的珊瑚个体，黄字 = 该框株数'}</div>
        </div>`
      }
      const trialBtn = isProUser
        ? ''
        : `<div style="margin-top:10px;padding-top:9px;border-top:1px dashed #e3eaf2;display:flex;align-items:center;justify-content:space-between;gap:8px">
            <div style="font-size:10.5px;color:#8a99a8;line-height:1.5">保育级专训 · 复杂光/水质校正<br/>修复珊瑚高精度 · 中英双语报告</div>
            <button onclick="window.__mpStartProTrial()" style="flex:none;font-size:11.5px;padding:7px 12px;border:0;border-radius:9px;background:linear-gradient(135deg,#3D87D6,#6FB0E4);color:#fff;font-weight:700;cursor:pointer">进入专业版 →</button>
          </div>`
      return `
      <div style="margin:10px 0;background:#fff;border-radius:16px;padding:14px;box-shadow:0 1px 6px rgba(16,35,31,.07);border:1px solid #eef1f5">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">
          <div style="font-size:14px;font-weight:700;color:#12233f">🧠 Agent 智能研判 · 多工具协同结论</div>
          ${tierBadge}
        </div>
        <div style="display:flex;align-items:center;gap:10px">
          <div style="flex:none;width:42px;height:42px;border-radius:12px;background:linear-gradient(135deg,#3D87D6,#6FB0E4);display:flex;align-items:center;justify-content:center;font-size:20px">🪸</div>
          <div style="flex:1;min-width:0">
            <div style="font-size:16px;font-weight:700;color:#12233f;line-height:1.3">${esc(lite.nameCn || '珊瑚')}</div>
            <div style="font-size:12px;color:#5a6b7b;font-style:italic">${esc(lite.scientificName || '')}</div>
          </div>
        </div>
        <div style="margin-top:8px;font-size:12px;color:#33475b;background:#f0f6ff;border-left:3px solid #3D87D6;border-radius:0 8px 8px 0;padding:8px 10px;line-height:1.7">${esc(lite.blurb || '')}</div>
        ${ag.speciesCompare ? `<div style="margin-top:6px;font-size:10.5px;color:#5a6b7b;line-height:1.6">${ag.speciesCompare.agreement ? '✓ 视觉识别与 DeepSeek 检索比对一致' : '自有库优先 · ' + esc(ag.speciesCompare.reason || 'DeepSeek 结果与本地候选不一致，按自有库输出')}</div>` : ''}
        <div style="margin-top:8px;display:flex;flex-wrap:wrap;gap:6px">
          ${cl.level ? `<span style="font-size:11px;padding:4px 10px;border-radius:10px;background:#e8f5e9;color:#2e7d32;font-weight:600">热压力：${esc(cl.level)}</span>` : ''}
          ${pl.level ? `<span style="font-size:11px;padding:4px 10px;border-radius:10px;background:#e3f2fd;color:#1565c0;font-weight:600">保育建议：${esc(pl.level)}</span>` : ''}
        </div>
        <div style="margin-top:9px;padding:10px 12px;border-radius:12px;background:linear-gradient(135deg,#e3f2fd,#bbdefb);border:1px solid #bbdefb">
          <div style="display:flex;align-items:center;justify-content:space-between">
            <div style="font-size:12px;font-weight:700;color:#2E6EAE">🌡 气候韧性指数</div>
            <div style="font-size:20px;font-weight:800;color:#2E6EAE">${rs.score != null ? Number(rs.score) : '—'}<span style="font-size:11px;font-weight:600;margin-left:4px">${esc(rs.label || '')}</span></div>
          </div>
          <div style="margin-top:6px;display:flex;flex-direction:column;gap:3px">${driverRows}</div>
          <div style="margin-top:6px;font-size:9.5px;color:#5a6b7b;line-height:1.5">${esc(rs.note || '')}</div>
        </div>
        <div style="margin-top:9px;padding:10px 12px;border-radius:12px;background:#f5f8fb;border:1px solid #e8eef5">
          <div style="display:flex;align-items:center;justify-content:space-between">
            <div style="font-size:12px;font-weight:700;color:#12233f">NOAA 热压力</div>
            <div style="font-size:11px;color:#5a6b7b">${esc(String(fcPub.year || cl.year || ''))}</div>
          </div>
          <div style="display:flex;gap:8px;margin-top:6px">
            <div style="flex:1;background:#fff;border-radius:9px;padding:7px;text-align:center">
              <div style="font-size:16px;font-weight:700;color:${dhw >= 8 ? '#c62828' : dhw >= 4 ? '#b0741a' : '#2e7d32'}">${dhw.toFixed(2)}</div>
              <div style="font-size:9.5px;color:#8a99a8">DHW 峰值</div>
            </div>
            <div style="flex:1.4;background:#fff;border-radius:9px;padding:7px;text-align:center">
              <div style="font-size:12px;font-weight:600;color:#12233f">${esc(fcPub.level || cl.level || '')}</div>
              <div style="font-size:9.5px;color:#8a99a8;margin-top:2px">${esc(fcPub.anomalyNote || cl.summary || '')}</div>
            </div>
          </div>
          ${dhwBarsHtml}
        </div>
        <div style="margin-top:9px;padding:10px 12px;border-radius:12px;background:#fff;border:1px solid #e8eef5">
          <div style="display:flex;align-items:center;justify-content:space-between">
            <div style="font-size:12px;font-weight:700;color:#12233f">🛠 修复优先级 · 投放建议</div>
            <div style="font-size:13px;font-weight:700;color:${pLabel === '高' ? '#c62828' : pLabel === '中' ? '#b0741a' : '#2e7d32'}">${esc(pLabel)}${pScore != null ? ' · ' + pScore + ' 分' : ''}</div>
          </div>
          <div style="margin-top:6px">${actionsPub || '<div style="font-size:11px;color:#8a99a8">按当前热压力与白化状况，建议维持例行监测</div>'}</div>
        </div>
        ${healthHtml}
        ${countHtml2}
        <div style="margin-top:8px;font-size:11.5px;color:#5a6b7b">${esc(ag.advice || '')}</div>
        ${trialBtn}
        <div style="margin-top:6px;font-size:9.5px;color:#b0bcc8">${esc(ag.note || '')}</div>
      </div>`
    }
    const sp = ag.species || {}
    const t1 = sp.top1 || {}
    const cand = (sp.top5 || []).slice(1, 4)
    const th = ag.thermal || {}
    const f = th.forecast || {}
    const hist = f.history || {}
    const series = hist.series || []
    const pri = ag.priority || {}
    const rep = ag.report || {}
    const files = rep.files || {}
    const certaintyColor = { high: '#2e7d32', medium: '#b0741a', low: '#c62828' }
    const certaintyTxt = { high: '高置信', medium: '中置信', low: '低置信 · 建议人工复核' }

    // —— 物种块：唯一种级结论 + 候选 ——
    let speciesHtml = ''
    if (t1 && t1.scientificName) {
      speciesHtml = `
        <div style="display:flex;align-items:center;gap:10px;margin-top:2px">
          <div style="flex:none;width:42px;height:42px;border-radius:12px;background:linear-gradient(135deg,#3D87D6,#6FB0E4);display:flex;align-items:center;justify-content:center;font-size:20px">🪸</div>
          <div style="flex:1;min-width:0">
            <div style="font-size:16px;font-weight:700;color:#12233f;line-height:1.3">${esc(t1.nameCn || '')}</div>
            <div style="font-size:12px;color:#5a6b7b;font-style:italic">${esc(t1.scientificName || '')}</div>
          </div>
          <div style="flex:none;text-align:right">
            <div style="font-size:17px;font-weight:700;color:#3D87D6">${pct(t1.displayConfidence != null ? t1.displayConfidence : t1.confidence, 0)}</div>
            <div style="font-size:10px;color:#8a99a8">判别置信</div>
          </div>
        </div>
        <div style="margin-top:7px;display:flex;flex-wrap:wrap;gap:6px;align-items:center">
          <span style="font-size:11px;padding:3px 9px;border-radius:10px;background:${certaintyColor[sp.certainty] || '#8a99a8'}22;color:${certaintyColor[sp.certainty] || '#8a99a8'};font-weight:600">${certaintyTxt[sp.certainty] || '待复核'}</span>
          <span style="font-size:11px;color:#8a99a8">${esc(t1.family || '')}${t1.genus ? ' · ' + esc(t1.genus) + ' 属' : ''}</span>
        </div>`
      if (cand.length) {
        speciesHtml += `<div style="margin-top:8px;padding-top:8px;border-top:1px dashed #e3eaf2;font-size:11.5px;color:#5a6b7b">其他候选：` +
          cand.map((c) => `${esc(c.nameCn || c.scientificName)} ${(Number(c.displayConfidence != null ? c.displayConfidence : c.confidence) * 100).toFixed(0)}%`).join(' · ') + `</div>`
      }
      if (sp.reviewHint) {
        speciesHtml += `<div style="margin-top:7px;font-size:11.5px;color:#b0741a;background:#fbf1e0;border-radius:8px;padding:6px 9px">⚠️ ${esc(sp.reviewHint)}</div>`
      }
    } else {
      speciesHtml = '<div style="color:#8a99a8;font-size:12.5px">本图未取得种级结论（画面珊瑚占比过低或未绑定点位）</div>'
    }

    // —— 气候块 ——
    let thermalHtml = ''
    if (f && f.available) {
      const dhw = Number(f.dhwMax) || 0
      const dhwColor = dhw >= 8 ? '#c62828' : dhw >= 4 ? '#b0741a' : '#2e7d32'
      thermalHtml = `
        <div style="display:flex;gap:8px;margin-top:8px">
          <div style="flex:1;background:#f5f8fb;border-radius:10px;padding:8px 10px;text-align:center">
            <div style="font-size:16px;font-weight:700;color:${dhwColor}">${dhw.toFixed(2)}</div>
            <div style="font-size:10px;color:#8a99a8">DHW 峰值（${esc(String(f.year || ''))}）</div>
          </div>
          <div style="flex:1.4;background:#f5f8fb;border-radius:10px;padding:8px 10px;text-align:center">
            <div style="font-size:12.5px;font-weight:600;color:#12233f">${esc(f.level || '')}</div>
            <div style="font-size:10px;color:#8a99a8;margin-top:2px">${esc(f.anomalyNote || '')}</div>
          </div>
        </div>`
      if (series.length) {
        const bars = series.slice(-4).map((r) => {
          const h = Math.min(100, (Number(r.dhwMax) || 0) / 10 * 100)
          const c = (Number(r.dhwMax) || 0) >= 8 ? '#c62828' : (Number(r.dhwMax) || 0) >= 4 ? '#b0741a' : '#6FB0E4'
          return `<div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:2px">
            <div style="width:70%;height:34px;display:flex;align-items:flex-end"><div style="width:100%;height:${Math.max(6, h)}%;background:${c};border-radius:3px 3px 0 0"></div></div>
            <div style="font-size:9px;color:#8a99a8">${esc(String(r.year || ''))}</div>
          </div>`
        }).join('')
        thermalHtml += `<div style="margin-top:6px;font-size:10px;color:#8a99a8">往年 DHW 对比</div>
          <div style="display:flex;gap:6px;margin-top:3px">${bars}</div>`
      }
    }

    // —— 优先级块 ——
    let priHtml = ''
    if (pri && pri.label) {
      const pcolor = pri.label === '高' ? '#c62828' : pri.label === '中' ? '#b0741a' : '#2e7d32'
      priHtml = `
        <div style="display:flex;align-items:center;gap:8px;margin-top:8px">
          <span style="font-size:11px;color:#8a99a8">投放优先级</span>
          <span style="font-size:12px;font-weight:700;color:${pcolor}">${esc(pri.label)} · ${esc(String(pri.score == null ? '' : pri.score))} 分</span>
          <span style="font-size:10.5px;color:#8a99a8">${esc(pri.level || '')}</span>
        </div>`
    }

    // —— 个体计数块（珊瑚掩膜连通域，附加能力；有结果就显示）——
    let countHtml = ''
    const cc = res.coralCount || {}
    if (cc.count != null) {
      const ccUnc = cc.uncertain === true
      countHtml = `
        <div style="margin-top:9px;padding-top:9px;border-top:1px dashed #e3eaf2">
          <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:4px">
            <span style="font-size:11px;color:#8a99a8">珊瑚个体计数${ccUnc ? '（丛生折算）' : '（逐株）'}</span>
            <span style="font-size:13px;font-weight:700;color:#3D87D6">${ccUnc ? '约 ' : ''}${Number(cc.count)} 株${cc.confidence != null ? `<span style="font-size:10px;color:#8a99a8;font-weight:400"> · 把握 ${Math.round(Number(cc.confidence)*100)}%</span>` : ''}</span>
          </div>
          ${cc.sceneLabel ? `<div style="margin-top:3px;font-size:10px;color:#3d6a9e">📍 已按「${esc(cc.sceneLabel)}」场景自适应${cc.params && !ccUnc ? `（株间距 ${cc.params.minSep}px）` : ''}</div>` : ''}
          <div style="margin-top:4px;font-size:10px;color:#a4b1bd">${esc(cc.note || '珊瑚掩膜逐株计数（每峰=一株）')} · 耗时 ${Math.round(cc.elapsedMs || 0)} ms</div>
          ${cc.overlayUrl ? `<img src="${cc.overlayUrl}" style="display:block;width:100%;margin-top:6px;border-radius:9px;border:1px solid #e3eaf2" mode="widthFix">` : ''}
          <div style="margin-top:4px;font-size:10px;color:#a4b1bd">${ccUnc ? '红框 = 珊瑚丛团块范围（株间边界不可分，株数为折算约值）' : '红框 = 检出的珊瑚个体，黄字 = 该框株数'}</div>
        </div>`
    }
    // —— 健康构成可视化（活/部分白化/完全白化/死亡，四项自洽=100%）——
    let healthHtml2 = ''
    const hc2 = ag.healthComposition || res.healthComposition || {}
    if (hc2.components && hc2.components.length) {
      const seg2 = hc2.components.map((c) => {
        const sh = (Number(c.share) || 0) * 100
        return `<div style="flex:${Math.max(sh,0.5)};background:${c.color};height:100%" title="${esc(c.name)} ${sh.toFixed(0)}%"></div>`
      }).join('')
      const leg2 = hc2.components.map((c) => {
        const sh = ((Number(c.share) || 0) * 100).toFixed(0)
        const pc = (Number(c.pct) || 0).toFixed(1)
        return `<div style="display:flex;align-items:center;gap:5px;font-size:10.5px;color:#33475b">
          <span style="width:9px;height:9px;border-radius:2px;background:${c.color};flex:none"></span>
          <span style="flex:1">${esc(c.name)}</span><span style="font-weight:700;color:#12233f">${sh}%</span>
          <span style="color:#8a99a8;width:42px;text-align:right">${pc}%</span></div>`
      }).join('')
      const vdLine2 = (hc2.verdict && hc2.verdict.text)
        ? `<div style="margin-top:7px;font-size:10.5px;font-weight:600;color:#2E6EAE;background:rgba(61,135,214,0.07);border-left:3px solid #3D87D6;border-radius:0 8px 8px 0;padding:6px 8px;line-height:1.6">${esc(hc2.verdict.text)}</div>` : ''
      healthHtml2 = `<div style="margin-top:9px;padding-top:9px;border-top:1px dashed #e3eaf2">
        <div style="font-size:11px;color:#8a99a8;margin-bottom:6px">🪸 珊瑚健康构成（活/部分白化/完全白化/死亡）</div>
        <div style="display:flex;height:12px;border-radius:6px;overflow:hidden;background:#eef2f6">${seg2}</div>
        <div style="display:flex;flex-direction:column;gap:3px;margin-top:7px">${leg2}</div>
        ${vdLine2}
      </div>`
    }

    // —— 报告下载块 ——
    let repHtml = ''
    const repBtns = [
      ['html_zh', '中文报告'], ['pdf_zh', '中文 PDF'],
      ['html_en', 'English Report'], ['pdf_en', 'English PDF'],
    ].filter(([k]) => files[k] && files[k].url)
    if (repBtns.length) {
      repHtml = `<div style="margin-top:10px;padding-top:9px;border-top:1px dashed #e3eaf2">
        <div style="font-size:11px;color:#8a99a8;margin-bottom:6px">中英保育报告（已随识别生成）</div>
        <div style="display:flex;flex-wrap:wrap;gap:6px">` +
        repBtns.map(([k, label]) => `<a href="${esc(files[k].url)}" target="_blank" rel="noopener" download
          style="font-size:11.5px;padding:6px 12px;border-radius:9px;background:#3D87D6;color:#fff;text-decoration:none;font-weight:600">${esc(label)}</a>`).join('') +
        `</div></div>`
    }

    // —— summary + trace ——
    const trace = ag.trace || []
    const traceHtml = trace.length ? `
      <details style="margin-top:9px">
        <summary style="font-size:11px;color:#3D87D6;cursor:pointer;user-select:none">Agent 决策 trace（${trace.length} 步工具调用）</summary>
        <div style="margin-top:6px;font-size:10.5px;color:#5a6b7b;line-height:1.7">
          ${trace.map((s) => `<div>${s.step ? s.step + '. ' : ''}[${esc(s.tool || s.action || '')}] ${esc(s.observation || s.label || '')}</div>`).join('')}
        </div>
      </details>` : ''

    return `
      <div style="margin:10px 0;background:#fff;border-radius:16px;padding:14px;box-shadow:0 1px 6px rgba(16,35,31,.07);border:1px solid #eef1f5">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">
          <div style="font-size:14px;font-weight:700;color:#12233f">🤖 Agent 智能研判结论</div>
          <div style="font-size:10px;color:#8a99a8">识别耗时 ${(((Number(res.inferenceMs) || 0) / 1000) || 0).toFixed(1)}s</div>
        </div>
        ${(ag.summary) ? `<div style="font-size:12px;color:#33475b;background:#f0f6ff;border-left:3px solid #3D87D6;border-radius:0 8px 8px 0;padding:8px 10px;line-height:1.7;margin-bottom:10px">${esc(ag.summary)}</div>` : ''}
        ${speciesHtml}
        ${thermalHtml}
        ${priHtml}
        ${healthHtml2}
        ${countHtml}
        ${repHtml}
        ${traceHtml}
      </div>`
  },

  /* ==================== 识别 ==================== */
  /* DeepSeek 种类比对：主结果先出，比对返回后只刷新种类相关字段。 */
  _compareSpeciesAsync(res) {
    if (!res || !api || typeof api.compareSpecies !== 'function') return
    api.compareSpecies(res).then((j) => {
      if (!j || !j.species) return
      const next = JSON.parse(JSON.stringify(res))
      next.agent = next.agent || {}
      next.agent.speciesLite = j.species
      next.agent.speciesCompare = { agreement: j.agreement, reason: j.reason }
      next.species = next.species || {}
      next.species.top1 = j.species
      next.species.level = j.species.level || 'species'
      next.species.compare = { agreement: j.agreement, reason: j.reason }
      // 属级同步：种与属必须对应——DeepSeek 确定新种后，把它的属提到属级列表首位，
      // 避免下方属级占比仍停留在视觉判别的旧属（种属不一致）。
      const g = j.species.genus || String(j.species.scientificName || '').split(' ')[0]
      if (g && next.coralRegion && Array.isArray(next.coralRegion.top)) {
        const top = next.coralRegion.top
        const idx = top.findIndex((t) => t.genus === g)
        if (idx > 0) {
          const hit = top.splice(idx, 1)[0]
          top.unshift(hit)
        } else if (idx === -1) {
          top.unshift({
            genus: g,
            genusCn: (j.species.nameCn || '').slice(0, 3),
            confidence: j.species.confidence || 0.5,
            fromDeepSeek: true
          })
        }
        next.coralRegion.top = top.slice(0, 4)
        next.coralRegion.genusSynced = true
      }
      if (next.agent) next.agent.dominantGenus = g || next.agent.dominantGenus
      this.setData({ result: next, view: this.buildView(next) })
      try {
        if (window.__lastAnalysis) {
          window.__lastAnalysis.species = j.species.nameCn || ''
          window.__lastAnalysis.scientificName = j.species.scientificName || ''
        }
      } catch (e) { /* 非关键路径 */ }
      this.renderAgentCard(next)
    }).catch(() => { /* 比对失败时保留本地视觉结果，不影响主流程 */ })
  },

  // 加载提示极简：单一"识别中"状态，不再做预热探测/分阶段文案。
  _startLoadingTicker() {
    // 静态提示：识别中（保留方法名以兼容既有调用点）
    this.setData({ loadingText: '识别中…', loadingSub: 'AI 正在分析影像，通常几秒内完成' })
  },
  _stopLoadingTicker() {
    if (this._loadTimer) { clearInterval(this._loadTimer); this._loadTimer = null }
  },

  startAnalysis() {
    if (!this.data.imgPath) return
    this.setData({ state: 'loading', errorMsg: '', loadingText: '识别中…', loadingSub: 'AI 正在分析影像，通常几秒内完成' })
    this._startLoadingTicker()

    // ⚠️ 整段包 try/catch：参数求值阶段的**同步异常**（如变量未定义）不会进入 .catch，
    //    会把页面永久留在 loading（曾因 config 未 require 真实踩到）。这里兜底成 error 态。
    try {
      const sceneKey = (this.data.scenes[this.data.sceneIndex] || {}).key || 'auto'
      const p = api.recognize(this.data.imgPath, this.currentSite(), this.data.year,
                              this.data.month || null, sceneKey)
      if (!p || typeof p.then !== 'function') {
        this.setData({ state: 'error', errorMsg: '识别接口返回异常（未返回 Promise）' })
        return
      }
      p.then((res) => {
        this._stopLoadingTicker()
        this.setData({
          state: 'result',
          result: res,
          view: this.buildView(res)
        })
        // 暴露给右下 AI 对话浮层：带上本次识别结论 + 坐标 + 年份，让对话能结合实况回答
        try {
          const sp = (res.species && res.species.top1) || {}
          const cl = res.climate || {}
          const bg = ((res.agent || {}).bleachGrade) || {}
        window.__lastAnalysis = Object.assign({}, res, {
          lat: this.currentSite().lat, lon: this.currentSite().lon, year: this.data.year,
          species: sp.nameCn || '', scientificName: sp.scientificName || '',
          genus: sp.genus || '',
          bleach: (res.unifiedBleach || {}).level || (res.bleaching || {}).labelCn || '',
          bleachGrade: bg.level || '',
          dhw: cl.dhwMax, baa: cl.baaLabel || '', verdict: cl.verdict || '',
          live: !!cl.live,
          imgUrl: this.data.imgPath || ''   // 对话引用“这张照片”时自动附图
        })
        } catch (e) { /* 对话上下文非关键路径，失败不影响识别 */ }
        this.renderAgentCard(res)
        // 重度白化 → 前端自动上报监测（天敌由服务端检出时自动写库，前端不重复上报）
        this._autoReportIfNeeded(res)
        // DeepSeek 检索比对：异步更新种类卡，不阻塞主识别结果
        this._compareSpeciesAsync(res)
        // 用服务端返回的 availableYears 校准年份下拉（以实际数据为准，防止列表与后端不一致）
        if (res && res.climate && res.climate.availableYears) {
          this.mergeAvailableYears(res.climate.availableYears)
        }
        this.persistAndRecord(res)
      }).catch((e) => {
        this._stopLoadingTicker()
        this._showError(e)
      })
    } catch (e) {
      this._stopLoadingTicker()
      this._showError(e)
    }
  },

  /** 统一错误展示：主提示友好简短，技术细节只放一行小字，避免大段刺眼红字 */
  _showError(e) {
    const raw = String((e && e.message) || '')
    const netFail = /fetch|network|timeout|ECONN|Failed/i.test(raw)
    this.setData({
      state: 'error',
      errorMsg: netFail ? '评估服务暂未连接，请稍后重试' : '本次评估未能完成，请重试',
      errorDetail: raw ? ('技术信息：' + raw.replace(/\s+/g, ' ').slice(0, 120)) : ''
    })
  },

  onRetry() {
    if (this.data.imgPath) this.startAnalysis()
    else this.resetUpload()
  },

  /* ==================== 重度白化自动上报（南海联防监测） ====================
   * 识别到重度白化 / 死亡时前端静默自动上报（服务端不重复做）；
   * 棘冠海星命中由服务端 _predator_alert 自动写库，前端不再上报以免重复。
   * 同一张图只报一次，失败静默（不影响识别结果展示）。 */
  _autoReportIfNeeded(res) {
    try {
      const bgLevel = String((((res.agent || {}).bleachGrade) || {}).level || '')
      if (!/重度|死亡/.test(bgLevel) || res.predatorAlert) return
      // 防重复：同一张图本次会话只自动上报一次
      this._autoReportedKeys = this._autoReportedKeys || {}
      const key = (this.data.imgPath || '') + '|bleach'
      if (this._autoReportedKeys[key]) return
      this._autoReportedKeys[key] = 1
      api.cotsReport({
        count: 1, source: 'bleach_auto',
        site: this.data.siteName || '',
        lat: this.data.site && this.data.site.lat,
        lon: this.data.site && this.data.site.lon,
        note: 'AI 自动上报：识别到' + bgLevel + '，建议纳入联防监测与现场复核'
      }).then(() => {
        util.toast('重度白化已自动上报监测系统')
      }).catch(() => { /* 上报失败静默，不打扰识别主流程 */ })
    } catch (e) { /* 自动上报为附加能力，任何异常不影响识别结果 */ }
  },

  /* ==================== 视频 / 摄像头接入入口 ==================== */
  goCamera() {
    try { wx.navigateTo({ url: '/pages/camera/camera' }) }
    catch (e) { wx.showToast({ title: '实时海景页暂不可用', icon: 'none' }) }
  },

  /* ==================== 历史记录（本地持久化） ==================== */
  persistAndRecord(res) {
    const c = res.cover || {}
    const cr = res.coralRegion || {}
    const topGenus = (cr.top && cr.top[0] && cr.top[0].genus) || ''
    // 历史数字统一口径：与结果页覆盖卡/Agent 研判同源（健康构成优先），存百分数
    const ag = res.agent || {}
    const hcAg = ag.healthComposition || null
    let alivePct = (Number(c.alivePct) || 0) * 100
    let bleachedPct = (Number(c.bleachedPct) || 0) * 100
    let deadPct = (Number(c.deadPct) || 0) * 100
    let coralTotalPct = (Number(c.coralTotalPct) || 0) * 100
    if (hcAg && Array.isArray(hcAg.components)) {
      const comp = {}
      hcAg.components.forEach((x) => { comp[x.key] = x })
      const pct = (k) => Number((comp[k] && comp[k].pct) || 0)
      alivePct = pct('healthy')
      bleachedPct = pct('partial') + pct('complete')
      deadPct = pct('dead')
      coralTotalPct = (Number(hcAg.coralCoverPct) || 0) * 100
    }
    const r1 = (x) => Math.round(Number(x) * 10) / 10
    // 图片转存到本地用户目录，避免临时文件失效
    const finish = (savedPath) => {
      const list = this.data.history.slice()
      list.unshift({
        // ⚠️ 不能只用 Date.now()：连续两次分析落在同一毫秒会 ID 冲突，
        //    导致 onHistoryTap 取到错误记录。加随机后缀保证唯一。
        id: Date.now() + '-' + Math.random().toString(36).slice(2, 8),
        time: this.formatTime(new Date()),
        img: savedPath || this.data.imgPath,
        pctUnit: true,   // 已归一为百分数，防止 _normHist 重复放大
        alivePct: r1(alivePct),
        bleachedPct: r1(bleachedPct),
        deadPct: r1(deadPct),
        coralTotalPct: r1(coralTotalPct),
        bleachingShare: r1(((hcAg && hcAg.components || []).reduce((s, x) => (x.key === 'partial' || x.key === 'complete') ? s + (Number(x.share) || 0) : s, 0)) * 100),
        topGenus: topGenus,
        result: res
      })
      const trimmed = list.slice(0, HMAX).map((h) => this._normHist(h))
      wx.setStorageSync(HKEY, trimmed)
      // ⚠️ `FileSystemManager.saveFile` 会**移动**临时文件：调用成功后 `tempFilePath` 就不可用了。
      //    所以保存成功后必须把 imgPath 也换成持久路径，否则预览图/结果图会加载失败
      //    （DevTools 控制台报 `Failed to load image .../__tmp__/xxx.jpg`，真机上同样会白图）。
      const shown = savedPath || this.data.imgPath
      this.setData({ history: trimmed, savedImgPath: savedPath || '', imgPath: shown, imgFailed: false })
    }

    try {
      wx.getFileSystemManager().saveFile({
        tempFilePath: this.data.imgPath,
        success: (r) => finish(r.savedFilePath),
        fail: () => finish('')
      })
    } catch (e) {
      finish('')
    }
  },

  /* ==================== 历史记录（本地持久化） ==================== */
  /* 历史条目数字统一口径：全部换算为「占画面百分数」（1 位小数），与结果页覆盖卡同源。
   * · 新结果带 Agent 健康构成 → 活/白化直接用融合值（与覆盖卡、Agent 研判逐位一致）；
   * · 旧记录存的是 0~1 小数 → ×100；归一后的记录带 pctUnit 标记，防止重复放大。 */
  _normHist(it) {
    const h = Object.assign({}, it)
    if (!h.pctUnit) {
      const res = h.result || {}
      const hc = (res.agent && res.agent.healthComposition) || null
      if (hc && Array.isArray(hc.components)) {
        const comp = {}
        hc.components.forEach((x) => { comp[x.key] = x })
        const pct = (k) => Number((comp[k] && comp[k].pct) || 0)
        h.alivePct = pct('healthy')
        h.bleachedPct = pct('partial') + pct('complete')
        h.coralTotalPct = (Number(hc.coralCoverPct) || 0) * 100
        h.deadPct = pct('dead')
      } else {
        h.alivePct = (Number(h.alivePct) || 0) * 100
        h.bleachedPct = (Number(h.bleachedPct) || 0) * 100
        h.deadPct = (Number(h.deadPct) || 0) * 100
        h.coralTotalPct = (Number(h.coralTotalPct) || 0) * 100
      }
      h.pctUnit = true
    }
    const r1 = (x) => Math.round(Number(x) * 10) / 10
    h.alivePct = r1(h.alivePct)
    h.bleachedPct = r1(h.bleachedPct)
    h.deadPct = r1(h.deadPct)
    h.coralTotalPct = r1(h.coralTotalPct)
    return h
  },

  loadHistory() {
    const list = wx.getStorageSync(HKEY)
    this.setData({ history: (Array.isArray(list) ? list : []).map((h) => this._normHist(h)) })
  },

  onHistoryTap(e) {
    const id = e.currentTarget.dataset.id
    const item = this.data.history.filter((h) => h.id === id)[0]
    if (!item || !item.result) {
      util.toast('该记录缺少完整数据')
      return
    }
    this.setData({
      state: 'result',
      result: item.result,
      view: this.buildView(item.result),
      imgPath: item.img || '',
      imgFailed: false,      // 新记录重新尝试加载；若路径已失效由 onImgError 兜底
    })
    this.renderAgentCard(item.result)
    wx.pageScrollTo({ scrollTop: 0, duration: 200 })
  },

  clearHistory() {
    if (!this.data.history.length) return
    wx.showModal({
      title: '清空识别历史',
      content: '将删除本机保存的 ' + this.data.history.length + ' 条识别记录，确定吗？',
      confirmColor: '#FF7043',
      success: (r) => {
        if (!r.confirm) return
        wx.removeStorageSync(HKEY)
        this.setData({ history: [] })
        util.toast('已清空')
      }
    })
  },

  /* 服务状态自检：评估失败时帮用户定位问题 */
  checkService() {
    util.toast('正在检查评估服务...')
    wx.request({
      url: require('../../utils/config.js').CORAL_API + '/health',
      timeout: 8000,
      success: (r) => {
        if (r.statusCode === 200 && r.data && r.data.status === 'ok') {
          const d = r.data
          const seg = d.segmentation === 'loaded' ? '分割已加载' : '分割缺失'
          const sp = d.species === 'loaded' ? '属分类已加载' : '属分类未训练'
          util.toast('服务正常 · ' + seg + ' · ' + sp, 'success')
        } else {
          util.toast('服务返回异常，请检查 serve_fusion.py')
        }
      },
      fail: () => util.toast('服务未启动：请运行 python serve_fusion.py')
    })
  },

  formatTime(d) {
    const p = (n) => (n < 10 ? '0' + n : '' + n)
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) +
      ' ' + p(d.getHours()) + ':' + p(d.getMinutes())
  },

  /* ==================== 分享 ==================== */
  onShareAppMessage() {
    const v = this.data.view || {}
    const title = v.coralTotal != null
      ? '这片礁区珊瑚覆盖 ' + v.coralTotal + '%，一起来守护珊瑚礁'
      : '蓝珊AI · 拍照评估礁区覆盖率与珊瑚属'
    return { title, path: '/pages/ai/ai' }
  }
}))
