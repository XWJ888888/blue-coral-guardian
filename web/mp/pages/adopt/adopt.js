/**
 * 认养页
 * - 虚拟认养：养成玩法（喂养/任务/积分/商城/新珊瑚）
 * - 实体认养：产品下单（JSAPI 支付）+ 碳汇 + 我的珊瑚
 */
const api = require('../../utils/api.js')
const util = require('../../utils/util.js')
const mock = require('../../utils/mock.js')
const config = require('../../utils/config.js')
const stepsUtil = require('../../utils/steps.js')
const app = getApp()

/* 任务按钮文案映射 */
const TASK_BTN = {
  checkin: '领取',
  share: '去完成',
  learn: '去学习',
  donate: '去捐赠',
  quiz: '去答题',
  steps: '去记录',
  welfare: '去参加'
}

const pageI18n = require('../../utils/page-i18n.js')

Page(pageI18n.wrap({
  data: {
    statusBarHeight: 20,
    type: 0, // 0虚拟 1实体

    /* 虚拟养成 */
    points: 0,
    growth: 0,
    corals: [],
    shop: {},
    tasks: [],
    feedingAnim: false,

    /* 实体认养 */
    submitted: {},          // 已提交意向的套餐（按钮变成「已提交意向」）
    products: [],
    myCorals: [],
    carbon: { value: 0, unit: 'g CO₂' },
    carbonDeg: 0,

    /* 喂养弹窗 */
    feedModal: false,
    feeds: [],

    /* 公益活动弹窗 */
    welfareModal: false,
    welfareActivities: []
  },

  onLoad() {
    this.setData({
      statusBarHeight: (app.globalData && app.globalData.statusBarHeight) || 20,
      feeds: mock.feeds,
      welfareActivities: mock.welfareActivities
    })
    this.loadAll()
    this.initSteps()
  },

  /* ================= 步数兑换积分（本地计步，按天累计） ================= */
  initSteps() {
    this._steps = stepsUtil
    const cur = stepsUtil.getToday()
    this.setData({
      stepsToday: cur,
      stepGoal: 5000,
      stepPct: Math.min(Math.round((cur / 5000) * 100), 100)
    })
    const mode = stepsUtil.start((v) => {
      this.setData({ stepsToday: v, stepPct: Math.min(Math.round((v / 5000) * 100), 100) })
      this.syncStepsTask()
    }, (env) => {
      // 桌面浏览器有 API 无传感器时，延迟回调更正为演示模式
      this.setData({ stepMode: env })
    })
  },

  /** 把最新步数状态同步到任务列表里的「步数达标」按钮（达标→领取，未达标→去记录） */
  syncStepsTask() {
    const goal = this.data.stepGoal || 5000
    const v = this.data.stepsToday || 0
    const tasks = (this.data.tasks || []).map((t) => {
      if (t.id !== 'steps') return t
      return Object.assign({}, t, { btnText: v >= goal ? '领取' : '去记录' })
    })
    this.setData({ tasks })
  },

  onUnload() { if (this._steps) this._steps.stop() },

  /** 手动同步步数：优先微信运动（分层提示），失败回落本地计步/演示增量 */
  onStepSync() {
    const s = this._steps
    if (!s) return
    s.syncWeRun().then((v) => {
      const val = s.setExternal(v)
      this.setData({ stepsToday: val, stepPct: Math.min(Math.round((val / 5000) * 100), 100) })
      this.syncStepsTask()
      util.toast('微信运动同步成功：今日 ' + val + ' 步')
    }).catch((err) => {
      // 回落：本地传感器/演示增量，保证进度条有反馈
      s.demoSync()
      const v = s.getToday()
      this.setData({ stepsToday: v, stepPct: Math.min(Math.round((v / 5000) * 100), 100) })
      this.syncStepsTask()
      util.toast((err && err.userFriendly) ? err.message : '已同步演示步数')
    })
  },

  /** 步数达标领取积分（复用任务体系 steps 任务，每日一次） */
  onStepClaim() {
    if (this.data.stepsToday < this.data.stepGoal) {
      util.toast('还差 ' + (this.data.stepGoal - this.data.stepsToday) + ' 步，走走看～')
      return
    }
    api.claimTask('steps').then((res) => {
      util.toast('达标！积分 +' + (res && res.reward ? res.reward : 15))
      this.refreshVirtual()
    }).catch((err) => util.toast(err.message))
  },

  onShow() {
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().setData({ selected: 1 })
    }
    // 从商城/捐赠/答题等页面返回时刷新任务与状态
    if (this._loaded) this.refreshVirtual()
  },

  loadAll() {
    this.refreshVirtual()
    api.getEntityProducts().then((list) => this.setData({ products: list || [] })).catch(() => {})
    api.getMyCorals().then((list) => this.setData({ myCorals: list || [] })).catch(() => {})
    api.getCarbon().then((c) => {
      // 环形进度：以 300g 为满环
      const deg = Math.min(Math.round(((c.value || 0) / 300) * 360), 360)
      this.setData({ carbon: c, carbonDeg: deg })
    }).catch(() => {})
    this._loaded = true
  },

  /* 刷新虚拟养成状态 + 任务列表 */
  refreshVirtual() {
    api.getVirtualState().then((s) => {
      this.setData({
        points: s.points,
        growth: s.growth || 0,
        corals: s.corals || [],
        shop: s.shop || {}
      })
    }).catch(() => {})
    api.getTasks().then((d) => {
      const list = (d.list || []).map((t) => Object.assign({}, t, { btnText: TASK_BTN[t.id] || '去完成' }))
      this.setData({ tasks: list })
      // 步数任务按钮按当前实际步数校正（达标→领取，未达标→去记录）
      this.syncStepsTask()
    }).catch(() => {})
  },

  switchType(e) {
    this.setData({ type: Number(e.currentTarget.dataset.type) })
  },

  /* ================= 虚拟养成 ================= */

  /* 喂养珊瑚：无养料提示去商城，有养料打开喂养弹窗 */
  onFeed() {
    if (this.data.growth >= 100) {
      util.toast('珊瑚已成熟！可认养新珊瑚')
      return
    }
    const shop = this.data.shop
    const has = mock.feeds.some((f) => (shop[f.key] || 0) > 0)
    if (!has) {
      util.toast('没有养料了！去积分商城购买吧')
      return
    }
    this.setData({ feedModal: true })
  },

  closeFeed() {
    this.setData({ feedModal: false })
  },

  /* 使用养料 */
  onUseFeed(e) {
    const key = e.currentTarget.dataset.key
    api.useFeed(key).then((s) => {
      this.applyState(s)
      this.setData({ feedModal: false, feedingAnim: true })
      const feed = mock.feeds.filter((f) => f.key === key)[0]
      util.toast('喂养成功！成长 +' + feed.growth + '%')
      setTimeout(() => this.setData({ feedingAnim: false }), 700)
    }).catch((err) => util.toast(err.message))
  },

  /* 直接购买养料 */
  onBuyFeed(e) {
    const key = e.currentTarget.dataset.key
    api.buyFeed(key).then((s) => {
      this.applyState(s)
      const feed = mock.feeds.filter((f) => f.key === key)[0]
      util.toast('购买成功！获得 ' + feed.icon + ' ' + feed.name)
    }).catch((err) => util.toast(err.message))
  },

  applyState(s) {
    this.setData({
      points: s.points,
      growth: s.growth || 0,
      corals: s.corals || [],
      shop: s.shop || {}
    })
  },

  goShop() {
    wx.navigateTo({ url: '/pages/shop/shop' })
  },

  goVirtualCert() {
    wx.navigateTo({ url: '/pages/cert/cert?type=virtual' })
  },

  /* 认养新虚拟珊瑚 */
  onAdoptNew() {
    api.adoptNewCoral().then((s) => {
      this.applyState(s)
      util.toast('🎉 恭喜！新珊瑚加入你的海底花园')
    }).catch((err) => util.toast(err.message))
  },

  /* 任务点击 */
  onTaskTap(e) {
    const id = e.currentTarget.dataset.id
    const action = e.currentTarget.dataset.action
    switch (action) {
      case 'claim':
        this.claimTask(id)
        break
      case 'steps':
        // 步数任务：走统一校验（未达标提示差多少步），与顶部步数卡同源
        this.onStepClaim()
        break
      case 'learn':
        wx.switchTab({ url: '/pages/knowledge/knowledge' })
        break
      case 'donate':
        wx.navigateTo({ url: '/pages/donate/donate' })
        break
      case 'quiz':
        wx.navigateTo({ url: '/pages/quiz/quiz' })
        break
      case 'welfare':
        this.setData({ welfareModal: true })
        break
      case 'share':
        // 网页版没有微信分享面板：点「去完成」直接算完成（小程序端仍可走分享面板）
        api.claimTask('share').then((res) => {
          util.toast('分享成功！积分 +' + (res && res.reward ? res.reward : 20))
          this.refreshVirtual()
        }).catch(() => {})                 // 已经完成过就不再提示，避免重复弹窗
        break
    }
  },

  claimTask(id) {
    // 步数任务双保险：领取前再校验一次今日步数
    if (id === 'steps' && (this.data.stepsToday || 0) < (this.data.stepGoal || 5000)) {
      util.toast('今日步数未满 5000 步，先「同步步数」吧')
      return
    }
    api.claimTask(id).then((res) => {
      util.toast('完成！积分 +' + res.reward)
      this.refreshVirtual()
    }).catch((err) => util.toast(err.message))
  },

  /* 分享任务：分享即完成 */
  onShareAppMessage() {
    const shareTask = this.data.tasks.filter((t) => t.id === 'share' && !t.done)[0]
    if (shareTask) {
      api.claimTask('share').then(() => {
        util.toast('分享成功！积分 +' + shareTask.points)
        this.refreshVirtual()
      }).catch(() => {})
    }
    return {
      title: '我在蓝珊认养了一株珊瑚，一起来守护海洋吧！',
      path: '/pages/index/index'
    }
  },

  /* 公益活动 */
  closeWelfare() {
    this.setData({ welfareModal: false })
  },

  onWelfareJoin() {
    this.setData({ welfareModal: false })
    this.claimTask('welfare')
  },

  /* ================= 实体认养 ================= */

  /**
   * 实体认养下单
   * Mock：直接成功；真实后端：返回 payParams 时调起 wx.requestPayment（JSAPI）
   */
  onBuy(e) {
    const id = e.currentTarget.dataset.id
    const product = this.data.products.filter((p) => p.id === id)[0]
    if (!product) return

    if (!util.ensureLogin('请先登录后认养')) return

    wx.showModal({
      title: '确认认养',
      content: product.title + ' · ¥' + product.price + product.priceUnit + '，确认下单？',
      confirmColor: '#3D87D6',
      success: (res) => {
        if (!res.confirm) return
        /* Demo：不接支付。这里仍写一条订单（闭环，可在数据里查到），
           同时把按钮置为「已提交意向」，并引导打电话联系工作人员 */
        api.createOrder(product).catch(() => {})
        // 用整对象覆盖，避免依赖 setData 的路径语法（两端行为更一致）
        const submitted = Object.assign({}, this.data.submitted)
        submitted[product.id] = true
        this.setData({ submitted })
        wx.showModal({
          title: '联系工作人员',
          content: '请拨打 ' + config.SERVICE_PHONE + ' 联系工作人员',
          showCancel: false,
          confirmText: '知道了',
          confirmColor: '#3D87D6'
        })
      }
    })
  },

  goCamera() {
    wx.navigateTo({ url: '/pages/camera/camera' })
  },

  goCert() {
    wx.navigateTo({ url: '/pages/cert/cert?type=entity' })
  },

  goMyAdopt() {
    wx.navigateTo({ url: '/pages/my-adopt/my-adopt' })
  },

  goCoralDetail(e) {
    wx.navigateTo({ url: '/pages/coral-detail/coral-detail?id=' + e.currentTarget.dataset.id })
  }
}))
