/**
 * 礁栖动物图鉴列表页（第12轮新增，与珊瑚图鉴分开命名）
 * 类群：礁栖鱼类 / 底栖动物；支持搜索与联动查询（linked=珊瑚图鉴引用）
 * 注意：不使用 page-i18n.wrap——其 applyLang 会用全局拍平词条覆盖页面自定义 t，
 * 导致本页文案串到珊瑚图鉴文案（实测 intro 显示成"海洋常见珊瑚图鉴"）。
 */
const api = require('../../utils/api.js')
const util = require('../../utils/util.js')
const i18n = require('../../utils/i18n.js')

Page({
  data: {
    lang: 'zh',
    t: {},
    tabs: [],
    tab: 'all',
    items: [],
    total: 0,
    keyword: '',
    linkedFrom: '',
    loading: true
  },

  onLoad(options) {
    this.applyLang()
    this._all = []
    const linked = (options && options.linked) || ''
    this.setData({ linkedFrom: linked })
    api.getFaunaList(linked ? { linked, limit: 500 } : { limit: 500 }).then((d) => {
      this._all = (d.items || []).map((it) => Object.assign({}, it, {
        isFish: it.group === '礁栖鱼类'
      }))
      this.setData({ loading: false, total: d.total })
      this.render()
    }).catch((e) => {
      this.setData({ loading: false })
      util.toast((e && e.message) || i18n.pick('加载失败', 'Failed to load'))
    })
  },

  onShow() {
    if (i18n.getLang() !== this.data.lang) { this.applyLang(); this.render() }
  },

  applyLang() {
    const zh = i18n.getLang() !== 'en'
    this.setData({
      lang: i18n.getLang(),
      tabs: [
        { key: 'all', label: zh ? '全部' : 'All' },
        { key: '礁栖鱼类', label: zh ? '礁栖鱼类' : 'Reef fish' },
        { key: '底栖动物', label: zh ? '底栖动物' : 'Benthos' }
      ],
      t: {
        intro: zh ? '珊瑚礁的邻居们：礁栖鱼类与底栖动物，和珊瑚一起构成完整的礁区生态。'
                  : 'The neighbours of the reef: reef fish and benthic fauna living alongside corals.',
        search: zh ? '搜索名称 / 拉丁学名 / 科名 / 特征' : 'Search name / latin / family',
        linkedTip: zh ? '与该珊瑚共栖的礁栖动物' : 'Fauna associated with this coral',
        empty: zh ? '没有匹配的物种' : 'No matching species',
        loading: zh ? '正在加载礁栖动物图鉴…' : 'Loading reef fauna…'
      }
    })
  },

  render() {
    let all = this._all || []
    const tab = this.data.tab
    if (tab !== 'all') all = all.filter((it) => it.group === tab)
    const kw = (this.data.keyword || '').trim().toLowerCase()
    if (kw) {
      all = all.filter((it) => {
        const hay = [it.name, it.latin, it.genus, it.family, it.trait, it.desc]
          .map((v) => String(v == null ? '' : v).toLowerCase()).join(' ')
        return hay.indexOf(kw) !== -1
      })
    }
    this.setData({ items: all })
  },

  onTab(e) {
    this.setData({ tab: e.currentTarget.dataset.key || 'all' })
    this.render()
  },

  onSearch(e) {
    const v = (e && e.detail && e.detail.value != null) ? e.detail.value : (e && e.currentTarget && e.currentTarget.value) || ''
    this.setData({ keyword: v })
    this.render()
  },

  onClearSearch() {
    this.setData({ keyword: '' })
    this.render()
  },

  /* 点条目 → 礁栖动物详情页 */
  onFauna(e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    wx.navigateTo({ url: '/pages/fauna-detail/fauna-detail?id=' + encodeURIComponent(id) })
  },

  onShareAppMessage() {
    return {
      title: i18n.pick('礁栖动物图鉴 · 鱼类与底栖动物', 'Reef fauna guide · fish & benthos'),
      path: '/pages/fauna-guide/fauna-guide'
    }
  }
})
