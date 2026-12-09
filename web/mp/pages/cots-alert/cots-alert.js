/**
 * 珊瑚天敌预警 · 独立研判画面
 * ------------------------------------------------------------------
 * 用途：AI 识别命中长棘海星（棘冠海星）后，进入本页查看完整的天敌研判：
 *   · 命中画面（服务端标注图，彩色框标出海星）
 *   · 多因子严重度分级（确定性规则，GBRMPA/NOAA CRW 口径）
 *   · 区域监测态势 + 响应动作清单 + 局限前提
 *
 * 数据来源：window.__lastAnalysis（AI 页本次识别结果）+ POST /cots/assess
 * 无命中上下文时可「示例体验」：用内置海星示例图调用 /analyze 后研判。
 * 本页只渲染，不做数值推断；不新建进程、不加载任何权重。
 */
const util = require('../../utils/util.js')

function sameOrigin() {
  try {
    if (typeof location !== 'undefined' && /^https?:/.test(location.origin)) return location.origin
  } catch (e) {}
  return ''
}

function req(path, options) {
  const base = sameOrigin()
  if (!base) return Promise.reject(new Error('未发现评估服务'))
  const opt = options || {}
  return new Promise((resolve, reject) => {
    wx.request({
      url: base + path,
      method: opt.method || 'GET',
      data: opt.data || {},
      timeout: opt.timeout || 90000,
      header: { 'content-type': 'application/json' },
      success(res) {
        if (res.statusCode === 200 && res.data && res.data.ok) resolve(res.data)
        else reject(new Error((res.data && res.data.error) || ('服务异常(' + res.statusCode + ')')))
      },
      fail(err) { reject(err) }
    })
  })
}

/** 图片 URL 归一：相对路径补同源域名 */
function absUrl(u) {
  if (!u) return ''
  if (/^https?:/i.test(u) || /^data:/i.test(u)) return u
  const b = sameOrigin()
  return (b || '') + (u.charAt(0) === '/' ? u : ('/' + u))
}

Page({
  data: {
    loading: true,
    demoLoading: false,
    err: '',
    hasHit: false,
    imgUrl: '',
    annUrl: '',
    report: null,      // 分级研判结果
    predator: null,    // 原始警告
    stats: null,       // 区域监测态势
    site: '',
    levelGrade: '',    // 等级仪表 class
    factorRows: [],
    actionRows: [],
    fromDemo: false,
  },

  onLoad(options) {
    this.setData({ loading: true, err: '', fromDemo: !!options.demo })
    // 优先用本次识别上下文；无则尝试示例
    const ctx = this._context()
    if (ctx && this._hasHit(ctx)) {
      this._renderContext(ctx)
    } else if (options.demo) {
      this.runDemo()
    } else {
      // 无命中上下文：展示空态（引导去识别或示例体验），仍拉一次区域态势
      this.setData({ loading: false, hasHit: false })
      this._loadStats()
    }
  },

  /** 读取 AI 页暴露的本次识别上下文 */
  _context() {
    try {
      return (typeof window !== 'undefined' && window.__lastAnalysis) || null
    } catch (e) { return null }
  },

  _hasHit(ctx) {
    if (!ctx) return false
    return !!(ctx.predatorAlert || (ctx.cotsGuard && ctx.cotsGuard.hit))
  },

  /** 从识别上下文构造研判入参并调用服务端 */
  _renderContext(ctx) {
    const pa = ctx.predatorAlert || {}
    const sev = pa.severity || null
    const mt = ctx.multiTargets || {}
    const annUrl = absUrl(mt.annotatedUrl || '')
    const imgUrl = absUrl(ctx.imgUrl || '')
    this.setData({
      loading: false,
      hasHit: true,
      imgUrl: imgUrl,
      annUrl: annUrl,
      predator: pa,
      site: ctx.siteName || pa.site || '',
      report: sev,
    })
    if (sev) {
      this._applyReport(sev)
    } else {
      // 旧上下文无 severity（兼容）：调接口现算
      this._assess({
        cotsGuard: ctx.cotsGuard,
        detections: (mt.detections || []).filter(function (d) {
          return String(d.clsName || '').indexOf('crown-of-thorns') >= 0
        }),
        cover: ((ctx.cover || {}).alivePct),
        bleachGrade: ((ctx.agent || {}).bleachGrade) || ctx.unifiedBleach,
        climate: ctx.climate,
        lat: ctx.lat, lon: ctx.lon, site: ctx.siteName || '',
      })
    }
    this._loadStats()
  },

  /** 调用 /cots/assess 做多因子研判 */
  _assess(payload) {
    req('/cots/assess', { method: 'POST', data: payload }).then((d) => {
      this.setData({ report: d })
      this._applyReport(d)
    }).catch((e) => {
      this.setData({ err: (e && e.message) || '严重度研判失败' })
    })
  },

  /** 把研判结果整理成模板易渲染的行结构 */
  _applyReport(r) {
    const gradeMap = { green: 'g-green', blue: 'g-blue', amber: 'g-amber', red: 'g-red' }
    const factors = (r.factors || []).map(function (f) {
      return {
        key: f.key, name: f.name, value: f.value,
        scorePct: Math.round((f.score || 0) * 100),
        weightPct: Math.round((f.weight || 0) * 100),
        note: f.note, basis: f.basis,
        available: f.available !== false,
      }
    })
    const actions = (r.actions || []).map(function (a) {
      return { priority: a.priority, item: a.item }
    })
    this.setData({
      levelGrade: gradeMap[r.color] || 'g-blue',
      factorRows: factors,
      actionRows: actions,
    })
  },

  /** 区域监测态势 */
  _loadStats() {
    req('/monitor/stats', { method: 'GET', data: { days: 90 } }).then((d) => {
      this.setData({ stats: d })
    }).catch(function () { /* 态势非关键路径 */ })
  },

  /** 示例体验：上传内置海星示例图 → analyze → 研判 */
  runDemo() {
    if (this.data.demoLoading) return
    this.setData({ demoLoading: true, err: '', loading: true })
    const base = sameOrigin()
    if (!base) { this.setData({ demoLoading: false, loading: false, err: '未发现评估服务' }); return }
    const self = this
    // 读取示例图二进制为 base64 构造 multipart（APP 环境用 wx.request + FormData 受限，
    // 这里通过 downloadFile 拿到临时路径后，用 api.recognize 的同源封装上传）。
    wx.downloadFile({
      url: base + '/mp/assets/img/demo-cots.jpg',
      success(dl) {
        if (dl.statusCode !== 200) {
          self.setData({ demoLoading: false, loading: false, err: '示例图加载失败' })
          return
        }
        // 复用全局 recognize（内部走同源地址探测），上传示例图
        const api = require('../../utils/api.js')
        api.recognize(dl.tempFilePath, '西沙·永乐环礁', 2026).then((res) => {
          self.setData({ demoLoading: false, fromDemo: true })
          try { window.__lastAnalysis = Object.assign({}, res, { imgUrl: dl.tempFilePath }) } catch (e) {}
          self._renderContext(Object.assign({}, res, { imgUrl: dl.tempFilePath, siteName: '西沙·永乐环礁（示例）' }))
        }).catch((e) => {
          self.setData({ demoLoading: false, loading: false, err: (e && e.message) || '示例研判失败' })
        })
      },
      fail() { self.setData({ demoLoading: false, loading: false, err: '示例图下载失败' }) }
    })
  },

  goAnalyze() {
    try { wx.navigateBack() }
    catch (e) { try { wx.redirectTo({ url: '/pages/ai/ai' }) } catch (e2) {} }
  },

  goXuanji() {
    try { wx.navigateTo({ url: '/pages/xuanji/xuanji' }) }
    catch (e) { wx.showToast({ title: '玄玑工作台暂不可用', icon: 'none' }) }
  },

  previewImage() {
    const u = this.data.annUrl || this.data.imgUrl
    if (!u) return
    try { wx.previewImage({ urls: [u], current: u }) } catch (e) {}
  },
})
