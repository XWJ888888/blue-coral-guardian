/**
 * DIY 虚拟水族箱
 * - 从图鉴选珊瑚放入水箱 + 热带鱼/清洁生物
 * - 可调参数：水温/盐度/pH/光照/水流/喂食
 * - AI 养护问答：按当前配置生成兼容性研判 + 分步骤养护计划（/agent/v2/chat）
 */
const api = require('../../utils/api.js')

/* 热带鱼/清洁生物（虚拟缸内置物种） */
const FISH_PRESETS = [
  { id: 'clown', name: '小丑鱼', emoji: '🐠', note: '温和·好养', img: '/mp/assets/img/aqua_fish_clown.svg' },
  { id: 'blueTang', name: '蓝吊', emoji: '🐟', note: '需要游动空间', img: '/mp/assets/img/aqua_fish_tang.svg' },
  { id: 'butterfly', name: '蝶鱼', emoji: '🐡', note: '可能啄珊瑚', img: '/mp/assets/img/aqua_fish_yellow.svg' },
  { id: 'damsel', name: '蓝魔鬼', emoji: '🐘', note: '领地意识强', img: '/mp/assets/img/aqua_fish_damsel.svg' },
  { id: 'shrimp', name: '清洁虾', emoji: '🦐', note: '除害虫', img: '/mp/assets/img/aqua_shrimp.svg' },
  { id: 'snail', name: '食藻螺', emoji: '🐌', note: '控藻', img: '/mp/assets/img/aqua_snail.svg' },
]

function coralEmoji(c) {
  const s = String((c && (c.group || c.form || '')) + (c && c.name || ''))
  if (/分枝|鹿角|轴孔/.test(s)) return '🪸'
  if (/脑|团块|块状|蜂巢/.test(s)) return '🧠'
  if (/桌|蘑菇|盘/.test(s)) return '🍄'
  if (/软|皮革|手指/.test(s)) return '🌸'
  if (/气泡|泡泡/.test(s)) return '🫧'
  if (/笙|管/.test(s)) return '🎺'
  return '🪸'
}

/* 3D 建模资产映射：珊瑚形态 → SVG（渐变光照 + 投影 + 摇曳动画）。
   按形态细分 9 类，避免选择器里图标雷同难以区分 */
function coralImg(c) {
  const s = String((c && (c.group || c.form || '')) + ' ' + (c && c.name || ''))
  if (/笙|管/.test(s)) return '/mp/assets/img/aqua_coral_organ.svg'
  if (/柳|海扇|扇|网/.test(s)) return '/mp/assets/img/aqua_coral_fan.svg'
  if (/万花筒|团花|团块花/.test(s)) return '/mp/assets/img/aqua_coral_rose.svg'
  if (/牡丹|波纹|板叶|十字/.test(s)) return '/mp/assets/img/aqua_coral_pavona.svg'
  if (/蘑菇|盘|饼|桌/.test(s)) return '/mp/assets/img/aqua_coral_table.svg'
  if (/细枝|指形|指状/.test(s)) return '/mp/assets/img/aqua_coral_table.svg'
  if (/脑|团块|块状|蜂巢|球/.test(s)) return '/mp/assets/img/aqua_coral_brain.svg'
  if (/肉质|皮革|蓝绿/.test(s)) return '/mp/assets/img/aqua_coral_leather.svg'
  if (/软|海葵|手指/.test(s)) return '/mp/assets/img/aqua_anemone.svg'
  return '/mp/assets/img/aqua_coral_branch.svg'
}

const FISH_IMG = {
  clown: '/mp/assets/img/aqua_fish_clown.svg',
  blueTang: '/mp/assets/img/aqua_fish_tang.svg',
  butterfly: '/mp/assets/img/aqua_fish_yellow.svg',
  damsel: '/mp/assets/img/aqua_fish_damsel.svg',
  shrimp: '/mp/assets/img/aqua_shrimp.svg',
  snail: '/mp/assets/img/aqua_snail.svg',
}

function cleanMd(s) {
  return String(s || '')
    .replace(/^#{1,4}\s*/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/^\s*[-*]\s+/gm, '· ')
}

Page({
  data: {
    corals: [],
    placedCorals: [],
    fishList: FISH_PRESETS,
    placedFish: [],
    params: { temp: 25.5, salinity: 33, ph: 8.2, light: '中', flow: '中', feed: '隔日' },
    summary: '',
    advice: '',
    adviceLoading: false,
    MAX_CORAL: 12,
    MAX_FISH: 10,
  },

  onLoad() {
    this._seq = 0
    this.loadCorals()
  },

  loadCorals() {
    api.getHotSpecies().then((items) => {
      const corals = (items || []).slice(0, 12).map((c) => ({
        id: c.id, name: c.name, latin: c.latin || '',
        group: c.group || '', emoji: coralEmoji(c), img: coralImg(c),
      }))
      this.setData({ corals })
    }).catch(() => {
      this.setData({ corals: [
        { id: 'species-acropora-spp', name: '鹿角珊瑚', group: '造礁石珊瑚', emoji: '🪸', img: '/mp/assets/img/aqua_coral_branch.svg' },
        { id: 'species-diploria-spp', name: '脑珊瑚', group: '造礁石珊瑚', emoji: '🧠', img: '/mp/assets/img/aqua_coral_brain.svg' },
        { id: 'species-fungia-spp', name: '蘑菇珊瑚', group: '造礁石珊瑚', emoji: '🍄', img: '/mp/assets/img/aqua_coral_plate.svg' },
        { id: 'species-alcyonacea', name: '软珊瑚', group: '软珊瑚', emoji: '🌸', img: '/mp/assets/img/aqua_anemone.svg' },
      ] })
    })
  },

  /* —— 放珊瑚 / 收回 —— */
  addCoral(e) {
    const id = e.currentTarget.dataset && e.currentTarget.dataset.id
    const c = this.data.corals.filter((x) => x.id === id)[0]
    if (!c) return
    if (this.data.placedCorals.length >= this.data.MAX_CORAL) {
      return wx.showToast && wx.showToast({ title: '水箱最多 12 株', icon: 'none' })
    }
    const seq = this._seq = (this._seq + 1)
    const row = seq % 3 // 前中后三层景深
    const placed = this.data.placedCorals.concat([{
      key: 'c' + seq, id: c.id, name: c.name, emoji: c.emoji, img: c.img,
      left: 4 + ((seq * 37) % 86), bottom: 2 + row * 7,
      scale: row === 0 ? 1.25 : (row === 1 ? 1.0 : 0.8),
      blur: row === 0 ? 0 : (row === 1 ? 0.6 : 1.2),
    }])
    this.setData({ placedCorals: placed })
    this.syncSummary()
  },
  removeCoral(e) {
    const key = e.currentTarget.dataset && e.currentTarget.dataset.key
    this.setData({ placedCorals: this.data.placedCorals.filter((x) => x.key !== key) })
    this.syncSummary()
  },

  /* —— 放鱼 / 捞走 —— */
  addFish(e) {
    const id = e.currentTarget.dataset && e.currentTarget.dataset.id
    const f = FISH_PRESETS.filter((x) => x.id === id)[0]
    if (!f) return
    if (this.data.placedFish.length >= this.data.MAX_FISH) {
      return wx.showToast && wx.showToast({ title: '最多 10 条', icon: 'none' })
    }
    const seq = this._seq = (this._seq + 1)
    // 方向与运动自洽：flip=朝左游（起点靠右），否则朝右游（起点靠左）；scale 造成大小差异
    const flip = seq % 2 === 0
    const scale = 0.7 + ((seq * 13) % 60) / 100
    const imgStyle = flip ? 'transform:scaleX(-1) scale(' + scale + ')' : 'transform:scale(' + scale + ')'
    const placed = this.data.placedFish.concat([{
      key: 'f' + seq, id: f.id, name: f.name, emoji: f.emoji === '🐘' ? '🐟' : f.emoji,
      img: FISH_IMG[f.id] || '',
      left: flip ? 58 + ((seq * 31) % 28) : 4 + ((seq * 37) % 30),
      top: 8 + ((seq * 29) % 55),
      dur: 6 + (seq % 5) * 1.5, flip: flip, scale: scale, imgStyle: imgStyle,
    }])
    this.setData({ placedFish: placed })
    this.syncSummary()
  },
  removeFish(e) {
    const key = e.currentTarget.dataset && e.currentTarget.dataset.key
    this.setData({ placedFish: this.data.placedFish.filter((x) => x.key !== key) })
    this.syncSummary()
  },

  /* —— 参数 —— */
  stepParam(e) {
    const d = e.currentTarget.dataset || {}
    const k = d.k, delta = parseFloat(d.delta || '0')
    const p = Object.assign({}, this.data.params)
    const lim = { temp: [22, 30], salinity: [28, 38], ph: [7.8, 8.6] }
    if (lim[k]) {
      let v = Math.round((p[k] + delta) * 10) / 10
      v = Math.min(lim[k][1], Math.max(lim[k][0], v))
      p[k] = v
    }
    this.setData({ params: p })
    this.syncSummary()
  },
  pickParam(e) {
    const d = e.currentTarget.dataset || {}
    const p = Object.assign({}, this.data.params)
    p[d.k] = d.v
    this.setData({ params: p })
    this.syncSummary()
  },

  syncSummary() {
    const p = this.data.params
    const coralNames = {}
    this.data.placedCorals.forEach((c) => { coralNames[c.name] = (coralNames[c.name] || 0) + 1 })
    const fishNames = {}
    this.data.placedFish.forEach((f) => { fishNames[f.name] = (fishNames[f.name] || 0) + 1 })
    const coralTxt = Object.keys(coralNames).map((k) => k + '×' + coralNames[k]).join('、') || '（未放珊瑚）'
    const fishTxt = Object.keys(fishNames).map((k) => k + '×' + fishNames[k]).join('、') || '（未放生物）'
    this.setData({
      summary: `珊瑚 ${this.data.placedCorals.length} 株：${coralTxt}\n生物 ${this.data.placedFish.length} 只：${fishTxt}\n` +
        `水温 ${p.temp}℃ · 盐度 ${p.salinity}‰ · pH ${p.ph} · 光照${p.light} · 水流${p.flow} · 喂食${p.feed}`,
    })
  },

  /* —— AI 养护问答 —— */
  askAi() {
    if (this.data.adviceLoading) return
    if (!this.data.placedCorals.length) {
      return wx.showToast && wx.showToast({ title: '先选几株珊瑚放进水箱', icon: 'none' })
    }
    this.setData({ adviceLoading: true, advice: '' })
    const p = this.data.params
    const message =
      '我是海洋科普应用的虚拟水族箱玩家，当前配置如下，请给养护建议。\n' +
      '【珊瑚】' + this.data.summary.split('\n')[0].replace('珊瑚 ', '') + '\n' +
      '【生物】' + this.data.summary.split('\n')[1].replace('生物 ', '') + '\n' +
      `【参数】水温 ${p.temp}℃、盐度 ${p.salinity}‰、pH ${p.ph}、光照${p.light}、水流${p.flow}、喂食${p.feed}\n` +
      '请按三段回答（每段用短句、控制在 300 字内）：\n' +
      '1) 兼容性研判：珊瑚之间、珊瑚与鱼类的冲突（如蝶鱼啄食、领地攻击）；\n' +
      '2) 参数调整：哪些参数需要调、调成多少、为什么；\n' +
      '3) 分步骤养护计划：换水周期与水量、光照时长、喂食频率、日常监测指标（按步骤 1234 列出）。'
    Promise.resolve(api.resolveApiBase()).then((base) => {
      wx.request({
        url: (base || '') + '/agent/v2/chat',
        method: 'POST',
        timeout: 60000,
        data: { message },
        success: (res) => {
          let d = res.data
          if (typeof d === 'string') { try { d = JSON.parse(d) } catch (e) { d = null } }
          const ans = (d && (d.answer || d.reply || d.text)) || ''
          this.setData({ advice: cleanMd(ans) || '（AI 暂时没有返回内容，请稍后再试）' })
        },
        fail: () => this.setData({ advice: 'AI 服务连接失败，请检查网络后重试。' }),
        complete: () => this.setData({ adviceLoading: false }),
      })
    })
  },

  clearAll() {
    this.setData({ placedCorals: [], placedFish: [], advice: '', summary: '' })
  },

  onShareAppMessage() {
    return { title: '我在 DIY 虚拟珊瑚水族箱 🪸🐠', path: '/pages/index/index' }
  },
})
