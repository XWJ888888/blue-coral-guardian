/**
 * 全部珊瑚种类页
 */
const api = require('../../utils/api.js')
const util = require('../../utils/util.js')
const i18n = require('../../utils/i18n.js')

const T_KEYS = ['guide.intro', 'guide.hot', 'guide.all']

const pageI18n = require('../../utils/page-i18n.js')

Page(pageI18n.wrap({
  data: {
    lang: 'zh',
    t: {},
    hot: [],
    all: [],
    keyword: ''
  },

  onLoad() {
    this.applyLang()
    api.getAllSpecies().then((d) => {
      this._raw = d
      this.render()
    }).catch((e) => util.toast(e.message || i18n.pick('加载失败', 'Failed to load')))
  },

  onShow() {
    // 语言可能在首页被切过 → 回到本页时刷新
    if (i18n.getLang() !== this.data.lang) { this.applyLang(); this.render() }
  },

  /* ============ 中英切换 ============ */
  applyLang() {
    this.setData({ lang: i18n.getLang(), t: i18n.dict(T_KEYS) })
  },

  render() {
    const d = this._raw || {}
    let all = i18n.mapSpeciesList(d.all || [])
    const kw = (this.data.keyword || '').trim().toLowerCase()
    if (kw) {
      all = all.filter((it) => {
        const hay = [it.name, it.latin, it.genus, it.genusCn, it.family, it.desc, it.alias]
          .map((v) => String(v == null ? '' : v).toLowerCase()).join(' ')
        return hay.indexOf(kw) !== -1
      })
    }
    this.setData({ hot: i18n.mapSpeciesList(d.hot || []), all })
  },

  /* 搜索框实时过滤：中文名/拉丁名/属名/科名/描述 */
  onSearch(e) {
    const v = (e && e.detail && e.detail.value != null) ? e.detail.value : (e && e.currentTarget && e.currentTarget.value) || ''
    this.setData({ keyword: v })
    this.render()
  },

  /* 清空搜索 */
  onClearSearch() {
    this.setData({ keyword: '' })
    this.render()
  },

  /* 点条目 → 珊瑚种类详情页 */
  onSpecies(e) {
    const id = e.currentTarget.dataset.id
    if (!id) return
    wx.navigateTo({ url: '/pages/coral-species/coral-species?id=' + encodeURIComponent(id) })
  },

  onShareAppMessage() {
    return {
      title: i18n.pick('海洋珊瑚图鉴 · 多种品种一次看全',
                       'Ocean coral field guide · multiple taxa'),
      path: '/pages/all-species/all-species'
    }
  }
}))
