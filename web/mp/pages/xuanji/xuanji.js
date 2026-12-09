/**
 * 玄玑 · 珊瑚礁保育大模型 —— 专业研判工作台
 * ------------------------------------------------------------------
 * 接入形态：APP 内原生页面（pages/xuanji/xuanji），不新开进程、不加载权重。
 * 后端复用现有评估服务（serve_cloud.py）的两个轻量路由：
 *   GET  /workbench/flows  → 六专家注册表（结构化表单 schema）
 *   POST /workbench/run    → 确定性规则判定 + 证据溯源 + 可选语言组织
 *
 * 判定逻辑全部在服务端纯函数中（GB/T 45025-2024、NOAA CRW 官方口径），
 * 本页只负责渲染，不做任何数值推断，符合 APP 单基座架构与内存约束。
 */
const api = require('../../utils/api.js')
const util = require('../../utils/util.js')

/**
 * 同源直连：工作台页面本身由评估服务托管，location.origin 必然可达。
 * 绕开通用 resolveApiBase() 的设备候选探测（真机上它可能指向局域网旧地址）。
 */
function workbenchBase() {
  try {
    if (typeof location !== 'undefined' && /^https?:/.test(location.origin)) return location.origin
  } catch (e) {}
  return ''
}
function wbRequest(path, options) {
  const base = workbenchBase()
  if (!base) return Promise.reject(new Error('未发现评估服务'))
  const opt = options || {}
  return new Promise((resolve, reject) => {
    wx.request({
      url: base + path,
      method: opt.method || 'GET',
      data: opt.data || {},
      timeout: opt.timeout || 60000,
      header: { 'content-type': 'application/json' },
      success(res) {
        if (res.statusCode === 200 && res.data && res.data.ok) resolve(res.data)
        else reject(new Error((res.data && res.data.error) || ('服务异常(' + res.statusCode + ')')))
      },
      fail(err) { reject(err) }
    })
  })
}

Page({
  data: {
    flows: [],
    flowIndex: 0,
    flow: null,
    fields: [],
    numberFields: [],
    optionFields: [],
    form: {},
    running: false,
    result: null,
    loaded: false,
    err: '',
    evidenceCards: [],      // v0.4 影像证据卡片
    evidenceStatus: '',     // v0.4 证据注入状态提示
    hasEvidence: false,
    imgStatus: '',
    aiSummary: '', aiPoints: [], aiPriority: '', aiReview: '',
    techVer: '0.5.0',
    techRows: [],
    capAbilities: [
      '七专家研判：影像联合研判 / 礁区健康诊断 / 热压力预警 / 敌害处置 / 修复方案 / 物种鉴定 / 监测设计',
      '影像证据总线：照片先量化为结构化证据（数值 · 置信度 · 来源 · 局限），再回填研判',
      '结构化图表：条形 / 趋势 / 分级标尺 / 阶段轴，研判后自动生成',
      '结论可溯源：每条判定附依据口径、知识条目与输入来源标注'
    ],
    capLimits: [
      '判定由确定性规则与国标 / NOAA 口径生成，数值不臆造、不加载大模型权重',
      '区域级概念（如敌害密度）不会由单张照片推断，需现场调查数据回填',
      'AI 判读不替代人工核查与现场采样，重大决策以专业调查为准',
      '影像识别适用于常规水下光照，浑浊 / 深水劣质图像会标注低置信度'
    ]
    // v0.5 图表字段全部拍平在 data 顶层（chartTitle/isBars/chartBars/chartTicks/chartBands/chartStages/chartMarker*）
  },

  onLoad() {
    this.setData({ loaded: false, err: '' })
    // v0.4：读取识别页带入的影像分析结果，供证据总线抽取
    let cached = null
    try { cached = wx.getStorageSync('XUANJI_LAST_ANALYSIS') || null } catch (e) {}
    if (cached && (cached.success || cached.cover)) {
      this._lastAnalysis = cached
      this.setData({ hasEvidence: true, evidenceStatus: '已带入本次识别的影像证据' })
    }
    wbRequest('/workbench/flows').then((d) => {
      const flows = d.flows || []
      if (!flows.length) { this.setData({ loaded: true, err: '专家列表为空' }); return }
      this.setData({ flows, loaded: true })
      this._applyFlow(0, flows)
    }).catch((e) => {
      this.setData({ loaded: true, err: (e && e.message) || '专家列表加载失败' })
    })
    // 实时能力状态（知识库规模 / NOAA 在线 / 语言组织）
    wbRequest('/xuanji/status').then((s) => {
      const k = s.knowledge || {}, c = k.counts || {}, src = s.sources || {}
      const sources = [src.corals_db && '珊瑚图鉴', src.fauna_db && '礁栖动物', src.metrics && '指标库', src.tech_report && '技术报告'].filter(Boolean).join(' · ')
      this.setData({
        techVer: s.version || '0.5.0',
        techRows: [
          { k: '知识底座', v: (k.docs || 0) + ' 份文档（珊瑚 ' + (c.coral || 0) + ' · 动物 ' + (c.fauna || 0) + ' · 国标 ' + (c.standard || 0) + ' · 气候 ' + (c.climate || 0) + '）' },
          { k: 'NOAA CRW 档案', v: src.noaa_archive ? '1985–2026 逐格点 · 在线' : '离线（本地缓存）' },
          { k: '影像识别', v: '轻量视觉工具链 · 页内直传即识' },
          { k: '语言组织', v: s.llmKeyConfigured ? '大模型润色已启用' : '确定性文案' },
          { k: '数据源在线', v: sources || '—' }
        ]
      })
    }).catch(() => {})
  },

  // 切换专家：重置表单为默认值
  switchFlow(e) {
    const idx = Number(e.currentTarget.dataset.idx || 0)
    this._applyFlow(idx, this.data.flows)
  },

  _applyFlow(idx, flows) {
    const flow = flows[idx] || {}
    flow.desc = String(flow.desc || '').replace(/（对标[^）]*）/, '')   // 对标类文案不对外展示
    const fields = flow.fields || []
    const form = {}
    fields.forEach((f) => { form[f.key] = f.default })
    // 运行时不支持「f 循环 + i 条件」叠加，预处理成两组分别纯循环
    const numberFields = fields.filter((f) => f.type === 'number').map((f) => Object.assign({}, f, {
      defaultText: f.default != null ? ('默认 ' + f.default) : '请输入数字'
    }))
    const optionFields = fields.filter((f) => f.type !== 'number').map((f) => Object.assign({}, f, {
      opts: (f.options || []).map((o) => ({ label: o, on: f.default === o }))
    }))
    this.setData({ flowIndex: idx, flow, fields, numberFields, optionFields, form, result: null })
    this._clearChart()
    setTimeout(() => this._restoreInputs(), 60)
  },

  // 表单输入：直接改内存，不 setData（setData 会全量重绘并让输入框失焦）
  onFieldInput(e) {
    const key = e.currentTarget.dataset.key
    const field = (this.data.fields || []).find((f) => f.key === key)
    let v = e.detail.value
    if (field && field.type === 'number') v = Number(v)
    this.data.form = this.data.form || {}
    this.data.form[key] = v
  },

  // 重绘后把内存中的表单值写回 DOM（模板 input 不绑 value，避免逐字失焦）
  _restoreInputs() {
    try {
      const form = this.data.form || {}
      const list = document.querySelectorAll('.xj-form input[data-key]')
      for (const el of list) {
        const k = el.getAttribute('data-key')
        if (form[k] != null && String(el.value) !== String(form[k])) el.value = form[k]
      }
    } catch (e) {}
  },

  // 下拉选项：模板运行时无 picker，用 chip 行点击切换
  pickOption(e) {
    const key = e.currentTarget.dataset.key
    const val = e.currentTarget.dataset.val
    const optionFields = (this.data.optionFields || []).map((f) => f.key === key
      ? Object.assign({}, f, { opts: f.opts.map((o) => Object.assign({}, o, { on: o.label === val })) })
      : f)
    this.data.form[key] = val
    this.setData({ optionFields })
    setTimeout(() => this._restoreInputs(), 60)
  },

  // v0.4：清除已带入的影像证据
  clearEvidence() {
    this._lastAnalysis = null
    try { wx.removeStorageSync('XUANJI_LAST_ANALYSIS') } catch (e) {}
    this.setData({ hasEvidence: false, evidenceCards: [], evidenceStatus: '' })
  },

  // 影像来源：页内直接上传识别（复用 api.recognize，识别结果经证据总线自动带入）
  goCapture() {
    if (this._uploading) return
    wx.chooseMedia({
      count: 1, mediaType: ['image'], sizeType: ['compressed'],
      success: (r) => {
        const p = r.tempFiles && r.tempFiles[0] && r.tempFiles[0].tempFilePath
        if (!p) return
        this._uploading = true
        this.setData({ imgStatus: '⏳ 影像识别中，约需 5–20 秒…' })
        api.recognize(p).then((d) => {
          if (d && (d.success || d.cover != null)) {
            try { wx.setStorageSync('XUANJI_LAST_ANALYSIS', d) } catch (e) {}
            this._lastAnalysis = d
            this.setData({ hasEvidence: true, imgStatus: '',
              evidenceStatus: '已带入影像证据（本次上传识别）' })
            wx.showToast({ title: '影像证据已带入', icon: 'success' })
          } else {
            this.setData({ imgStatus: '⚠️ 识别未返回有效数据，可重试或手动填写参数' })
          }
        }).catch((e) => {
          this.setData({ imgStatus: '⚠️ 识别失败：' + ((e && e.message) || '网络异常') })
        }).then(() => { this._uploading = false })
      },
      fail: () => {}
    })
  },

  run() {
    if (this.data.running) return
    const flow = this.data.flow
    if (!flow) return
    this.setData({ running: true, err: '', result: null })
    const data = { flow: flow.id, inputs: this.data.form, polish: true }
    if (this._lastAnalysis) data.analysis = this._lastAnalysis   // 多模态证据注入
    wbRequest('/workbench/run', {
      method: 'POST', data, timeout: 60000
    }).then((d) => {
      this.setData({ running: false, result: this._shape(d),
        evidenceCards: this._shapeEvidence(d) })
      this._applyChart(d)
      // 科研级分析图（matplotlib 出版风）：异步生成，失败不影响主研判
      this.setData({ sciImage: '' })
      wbRequest('/xuanji/chart-image', {
        method: 'POST', data: d, timeout: 30000
      }).then((img) => { if (img && img.ok && img.image) this.setData({ sciImage: img.image }) })
        .catch(() => {})
    }).catch((e) => {
      this.setData({ running: false, err: (e && e.message) || '研判失败' })
    })
  },

  // v0.4：把图像证据转成模板友好结构（纯循环，不嵌套条件）
  _shapeEvidence(d) {
    return (d.evidence || []).map((e) => ({
      name: e.name || '',
      valueText: String(e.value == null ? '' : e.value) + (e.unit ? ' ' + e.unit : ''),
      confText: Math.round((e.confidence || 0) * 100) + '%',
      sourceText: e.source || ''
    }))
  },

  // v0.6：主图 + 辅图；spec → 顶层字段（运行时嵌套路径 f 循环/插值不可靠，拍平到 data 顶层）
  _chartPatch(c, p) {
    const flags = p === 'chart' ? ['isBars', 'isLine', 'isScale', 'isTl']
                                : ['is2Bars', 'is2Line', 'is2Scale', 'is2Tl']
    const patch = { [p + 'Title']: c.title || '', [p + 'Sub']: c.subtitle || '', [p + 'Src']: c.sourceNote || '' }
    flags.forEach((k) => { patch[k] = false })
    patch[p + 'Bars'] = []; patch[p + 'Ticks'] = []; patch[p + 'Bands'] = []; patch[p + 'Stages'] = []
    patch[p + 'MarkerPct'] = 0; patch[p + 'MarkerLabel'] = ''; patch[p + 'MarkerValue'] = ''
    const KIND = { bars: 0, line: 1, scale: 2, timeline: 3 }
    const kind = KIND[c.kind]
    if (kind !== undefined) patch[flags[kind]] = true
    if (c.kind === 'bars') {
      patch[p + 'Bars'] = (c.series || []).map((s) => ({
        label: s.label || '', display: s.display || '', pct: Math.round(s.pct || 0), tone: s.tone || 'info'
      }))
    } else if (c.kind === 'line') {
      patch[p + 'Ticks'] = (c.series || []).map((s) => ({
        pct: Math.round(s.pct || 0), tone: s.tone || 'info', label: s.label || ''
      }))
      patch[p + 'Bands'] = (c.bands || []).map((b) => ({ pct: Math.round(b.pct || 0), label: b.label || '' }))
    } else if (c.kind === 'scale') {
      const m = c.marker || {}
      patch[p + 'MarkerPct'] = Math.round(m.pct || 0)
      patch[p + 'MarkerLabel'] = m.label || ''
      patch[p + 'MarkerValue'] = m.value || ''
      patch[p + 'Bands'] = (c.bands || []).map((b) => ({ pct: Math.round(b.pct || 0), label: b.label || '' }))
    } else if (c.kind === 'timeline') {
      patch[p + 'Stages'] = (c.stages || []).map((s) => ({ label: s.label || '', span: s.span || '', detail: s.detail || '' }))
    }
    return patch
  },

  _applyChart(d) {
    const main = this._chartPatch(d.chart || {}, 'chart')
    const sub = this._chartPatch(d.chart2 || {}, 'chart2')
    this.setData(Object.assign(main, sub))
  },

  _clearChart() {
    this.setData(Object.assign(this._chartPatch({}, 'chart'), this._chartPatch({}, 'chart2')))
  },

  // 把服务端结构转成模板友好结构（避免在 WXML 里做复杂运算）
  _shape(d) {
    const g = d.grade || {}
    return {
      headline: d.headline || '',
      expert: d.expert || '',
      gradeLabel: g.label || '—',
      gradeColor: g.color || 'muted',
      latency: d.latencyMs || 0,
      narrative: d.narrative || '',
      aiSummary: (d.aiInsight || {}).summary || '',
      aiPoints: (d.aiInsight || {}).points || [],
      aiPriority: (d.aiInsight || {}).priority || '',
      aiReview: (d.aiInsight || {}).review || '',
      findings: (d.findings || []).map((x) => ({ text: x.text, basis: x.basis })),
      metrics: (d.metrics || []).map((m) => ({
        name: m.name,
        valueText: (m.value === 0 || m.value) ? String(m.value) : '',
        unit: m.unit || '',
        status: m.status || '',
        note: m.hint || m.basis || ''
      })),
      actions: (d.actions || []).map((a) => ({
        priority: a.priority, item: a.item, basis: a.basis
      })),
      caveats: d.caveats || [],
      sources: (d.sources || []).map((s) => ({
        id: s.id, exact: !!s.exact, title: s.title, source: s.source
      }))
    }
  },

  clearResult() {
    this.setData({ result: null, err: '' })
    this._clearChart()
  },

  onShareAppMessage() {
    return { title: '玄玑 · 珊瑚礁保育大模型研判工作台', path: '/pages/xuanji/xuanji' }
  }
})
