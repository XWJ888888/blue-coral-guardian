/**
 * 登录页（账号体系核心）
 * ------------------------------------------------------------------
 * 与官网共用同一套账号：
 *  1. 账号密码登录 —— 直接调用官网登录接口，同一 token
 *  2. 微信一键登录 —— wx.login code 换 openid：
 *     · 已绑定官网账号 → 直接返回 token，数据天然同步
 *     · 未绑定 → 引导输入官网账号密码完成绑定（wxBind）
 * ------------------------------------------------------------------
 */
const api = require('../../utils/api.js')
const util = require('../../utils/util.js')
const config = require('../../utils/config.js')
const app = getApp()

const pageI18n = require('../../utils/page-i18n.js')

Page(pageI18n.wrap({
  data: {
    mode: 'account', // account | wechat
    bindMode: false, // 微信未绑定，展示绑定表单
    isRegister: false, // 注册模式（服务端账号体系）
    from: '', // 登录来源意图：'pro' 表示从专业版工作台入口进入
    edition: 'public', // 登录页版本选择：public 公众版 | pro 专业版
    username: '',
    password: '',
    nickname: '',
    invite: '',
    agreed: false
  },

  /** 版本选择（公众版 / 专业版）：影响登录后的落地页 */
  onEditionTap(e) {
    const ed = e.currentTarget.dataset.ed
    if (ed !== this.data.edition) this.setData({ edition: ed })
  },

  /** 登录 / 注册 模式切换 */
  toggleMode() {
    this.setData({ isRegister: !this.data.isRegister })
  },

  /** 游客体验：写本地标记后进入首页，跳过登录墙（演示/体验友好） */
  guestEnter() {
    try { wx.setStorageSync('ls_guest', true) } catch (err) {}
    wx.switchTab({ url: '/pages/index/index' })
  },

  /** 专业版：跳转到更精确的网页端工作台（同源 index.html） */
  goProWeb() {
    const url = '/index.html'
    // #ifdef H5
    if (typeof window !== 'undefined' && window.location) {
      window.location.href = url
      return
    }
    // #endif
    try { wx.setStorageSync('ls_pro_web', true) } catch (err) {}
    // 小程序内没有 window 时提示用户用网页端打开
    if (typeof wx !== 'undefined' && wx.showModal) {
      wx.showModal({ title: '专业版工作台', content: '专业版请在网页端打开以获得更精确的识别。', showCancel: false })
    }
  },

  onLoad(options) {
    // 演示版只保留账号密码登录（微信一键登录/绑定已移除），这里强制回到账号模式
    // from=pro：来自专业版工作台的登录意图，登录后按账号角色分流去向
    const fromPro = options && options.from === 'pro'
    this.setData({ mode: 'account', from: fromPro ? 'pro' : '', edition: fromPro ? 'pro' : 'public' })
  },

  switchMode(e) {
    this.setData({ mode: e.currentTarget.dataset.mode, bindMode: false })
  },

  onInput(e) {
    const field = e.currentTarget.dataset.field
    this.setData({ [field]: e.detail.value })
  },

  toggleAgree() {
    this.setData({ agreed: !this.data.agreed })
  },

  /* 查看协议：type=agreement(用户协议) | privacy(隐私政策) */
  viewAgreement(e) {
    const type = e.currentTarget.dataset.type || 'agreement'
    wx.navigateTo({ url: '/pages/agreement/agreement?type=' + type })
  },

  checkAgree() {
    if (!this.data.agreed) {
      util.toast('请先阅读并同意用户协议与隐私政策')
      return false
    }
    return true
  },

  /* ============ 账号密码登录 ============ */
  onAccountLogin() {
    if (!this.checkAgree()) return
    const { username, password, nickname, invite, isRegister } = this.data
    if (!username || !password) {
      util.toast('请输入账号和密码')
      return
    }
    wx.showLoading({ title: isRegister ? '注册中...' : '登录中...', mask: true })
    const p = isRegister
      ? api.register({ username, password, nickname, invite })
      : api.login({ username, password })
    p.then((data) => {
      wx.hideLoading()
      this.loginSuccess(data)
    }).catch((e) => {
      wx.hideLoading()
      util.toast(e.message || (isRegister ? '注册失败' : '登录失败，请检查账号密码'))
    })
  },

  /* ============ 微信一键登录 ============ */
  onWxLogin() {
    if (!this.checkAgree()) return
    wx.login({
      success: (res) => {
        if (!res.code) {
          util.toast('微信登录失败，请重试')
          return
        }
        this._wxCode = res.code
        wx.showLoading({ title: '验证中...', mask: true })
        api.wxLogin(res.code).then((data) => {
          wx.hideLoading()
          if (data && data.bound) {
            // 已绑定官网账号：直接登录
            this.loginSuccess(data)
          } else {
            // 未绑定：进入绑定流程
            this.setData({ bindMode: true, mode: 'wechat' })
            util.toast('请绑定官网账号以同步数据')
          }
        }).catch((e) => {
          wx.hideLoading()
          util.toast(e.message || '微信登录失败')
        })
      },
      fail: () => util.toast('微信登录失败，请重试')
    })
  },

  /* ============ 绑定官网账号 ============ */
  onBindSubmit() {
    const { username, password } = this.data
    if (!username || !password) {
      util.toast('请输入官网账号和密码')
      return
    }
    wx.showLoading({ title: '绑定中...', mask: true })
    api.wxBind({
      username,
      password,
      code: this._wxCode // 后端可用于复核 openid
    }).then((data) => {
      wx.hideLoading()
      this.loginSuccess(data)
    }).catch((e) => {
      wx.hideLoading()
      util.toast(e.message || '绑定失败，请检查账号密码')
    })
  },

  cancelBind() {
    this.setData({ bindMode: false })
  },

  /* ============ 登录成功：统一落地（mock / 真实后端一致） ============ */
  loginSuccess(data) {
    if (data && data.token) {
      wx.setStorageSync(config.TOKEN_KEY, data.token)
    }
    if (data && data.user) {
      wx.setStorageSync(config.USER_KEY, data.user)
      app.globalData.userInfo = data.user
    }
    // 标记"已完成登录引导"，供启动拦截判断（游客不算登录）
    try { wx.setStorageSync('ls_logged', true) } catch (err) {}

    // 登录后按角色 + 意图分流：
    //   登录页选了「专业版」（或来自专业版入口）且账号有专业权限 → 保育 Agent 工作台
    //   选了专业版但账号无权限 → 公众版首页（toast 说明权限未开放）
    //   其余 → 公众版首页
    const wantPro = this.data.edition === 'pro' || this.data.from === 'pro'
    const isProUser = data && data.user && api.isPro(data.user)
    if (wantPro && !isProUser) {
      util.toast('该账号暂无专业版权限，先进入公众版', 'none')
    } else {
      util.toast(isProUser ? '专业权限已确认' : '登录成功，数据已同步', 'success')
    }
    setTimeout(() => {
      const target = (wantPro && isProUser) ? '/pages/pro/pro' : '/pages/index/index'
      // reLaunch 清栈，避免"停在登录页"的边界情况
      if (wx.reLaunch) {
        wx.reLaunch({ url: target })
      } else {
        wx.switchTab({ url: target })
      }
    }, 800)
  }
}))
