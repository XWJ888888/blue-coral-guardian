/**
 * 礁栖动物详情页（第12轮新增）
 * 数据源：礁栖动物图鉴（GET /fauna/item/{id}）
 * 板块：基础档案 / 特征习性 / 栖息珊瑚（联动珊瑚图鉴）
 */
const api = require('../../utils/api.js')
const util = require('../../utils/util.js')
const i18n = require('../../utils/i18n.js')

// 不使用 page-i18n.wrap：其 applyLang 会用全局拍平词条覆盖页面自定义 t（与 fauna-guide 同因）
Page({
  data: {
    item: null,
    rows: [],
    coralFriends: [],
    imgFail: false,
    credit: '',
    lang: 'zh',
    t: {}
  },

  onLoad(options) {
    this.applyLang()
    const id = (options && options.id) || ''
    if (!id) {
      util.toast(i18n.pick('缺少物种 id', 'Missing species id'))
      setTimeout(() => wx.navigateBack(), 800)
      return
    }
    api.getFaunaDetail(id).then((it) => {
      this._raw = it
      this.render()
    }).catch((e) => util.toast((e && e.message) || i18n.pick('加载失败', 'Failed to load')))
  },

  onShow() {
    if (i18n.getLang() !== this.data.lang) { this.applyLang(); this.render() }
  },

  applyLang() {
    const zh = i18n.getLang() !== 'en'
    this.setData({
      lang: i18n.getLang(),
      t: {
        archive: zh ? '基础档案' : 'Profile',
        trait: zh ? '特征与习性' : 'Traits & habits',
        friends: zh ? '栖息珊瑚 · 联动珊瑚图鉴' : 'Associated corals · linked guide',
        noFriend: zh ? '暂无关联珊瑚条目' : 'No linked coral entries',
        size: zh ? '尺寸' : 'Size',
        family: zh ? '科' : 'Family',
        group: zh ? '类群' : 'Group',
        diet: zh ? '食性' : 'Diet',
        habit: zh ? '习性' : 'Habits',
        dist: zh ? '分布' : 'Distribution',
        danger: zh ? '安全提示' : 'Safety',
        care: zh ? '饲养' : 'Aquarium',
        latin: zh ? '拉丁学名' : 'Scientific name'
      }
    })
  },

  render() {
    if (!this._raw) return
    const it = this._raw
    const zh = this.data.lang !== 'en'
    const t = this.data.t
    const rows = [
      [t.group, it.group], [t.family, it.family], [t.size, it.sizeCn],
      [t.diet, it.diet], [t.habit, it.habit], [t.dist, it.dist],
      [t.danger, it.danger], [t.care, it.care]
    ].filter((p) => p[1]).map((p) => ({ k: p[0], v: String(p[1]) }))
    const license = String(it.license || '').trim()
    const source = String(it.source || '').trim()
    const credit = (source || license)
      ? (license ? `${source} · ${license}` : source)
      : ''
    this.setData({ item: it, rows, credit })
    wx.setNavigationBarTitle({ title: it.name || '' })
    this.loadFriends(it.linked)
  },

  /* 解析 linked（GROUP:海葵 / genus:Acropora）→ 查珊瑚图鉴联动卡 */
  loadFriends(linked) {
    const refs = String(linked || '').split(',').map((s) => s.trim()).filter(Boolean)
    if (!refs.length) return
    const jobs = refs.map((r) => {
      if (r.indexOf('GROUP:') === 0) {
        return api.getCoralCatalog({ group: r.slice(6), limit: 6 })
          .then((d) => (d.items || []).slice(0, 4))
          .catch(() => [])
      }
      if (r.indexOf('genus:') === 0) {
        return api.getCoralCatalog({ genus: r.slice(6), limit: 6 })
          .then((d) => (d.items || []).slice(0, 4))
          .catch(() => [])
      }
      return Promise.resolve([])
    })
    Promise.all(jobs).then((groups) => {
      const seen = {}
      const friends = []
      groups.forEach((g) => g.forEach((c) => {
        if (c && c.id && !seen[c.id]) { seen[c.id] = 1; friends.push(c) }
      }))
      this.setData({ coralFriends: friends.slice(0, 8) })
    })
  },

  /* 联动卡 → 珊瑚种类详情页 */
  goCoral(e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    wx.navigateTo({ url: '/pages/coral-species/coral-species?id=' + encodeURIComponent(id) })
  },

  goCoralGuide() {
    wx.navigateTo({ url: '/pages/all-species/all-species' })
  },

  onHeroError() {
    this.setData({ imgFail: true })
  },

  onShareAppMessage() {
    const it = this.data.item || {}
    return {
      title: (it.name || '') + i18n.pick(' · 礁栖动物图鉴', ' · Reef fauna guide'),
      path: '/pages/fauna-detail/fauna-detail?id=' + (it.id || '')
    }
  }
})
