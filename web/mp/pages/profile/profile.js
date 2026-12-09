/**
 * 我的页
 * 登录态展示 + 服务菜单 + 珊瑚社区评论
 */
const api = require('../../utils/api.js')
const util = require('../../utils/util.js')
const mock = require('../../utils/mock.js')
const config = require('../../utils/config.js')
const app = getApp()

const pageI18n = require('../../utils/page-i18n.js')

Page(pageI18n.wrap({
  data: {
    statusBarHeight: 20,
    user: null,
    commentText: '',
    comments: [],
    menuGroups: [
      {
        title: '我的服务',
        items: [
          { icon: '', bg: 'center/52% no-repeat url(data:image/svg+xml,%3Csvg%20xmlns=%27http://www.w3.org/2000/svg%27%20viewBox=%270%200%2064%2064%27%3E%3Cdefs%3E%3ClinearGradient%20id=%27g%27%20x1=%270%27%20y1=%270%27%20x2=%271%27%20y2=%271%27%3E%3Cstop%20offset=%270%27%20stop-color=%27%234D9BE8%27/%3E%3Cstop%20offset=%271%27%20stop-color=%27%232E6EAE%27/%3E%3C/linearGradient%3E%3C/defs%3E%3Cpath%20d=%27M32%205%20L53%2012.5%20V30%20C53%2044.5%2044.5%2054%2032%2059%20C19.5%2054%2011%2044.5%2011%2030%20V12.5%20Z%27%20fill=%27url%28%23g%29%27/%3E%3Cpath%20d=%27M32%205%20L53%2012.5%20V30%20C53%2044.5%2044.5%2054%2032%2059%20C19.5%2054%2011%2044.5%2011%2030%20V12.5%20Z%27%20fill=%27none%27%20stroke=%27%23FFFFFF%27%20stroke-opacity=%270.5%27%20stroke-width=%272%27/%3E%3Cpath%20d=%27M32%205%20L53%2012.5%20V30%20C53%2044.5%2044.5%2054%2032%2059%20C19.5%2054%2011%2044.5%2011%2030%20V12.5%20Z%27%20fill=%27none%27%20stroke=%27%231E4F80%27%20stroke-opacity=%270.35%27%20stroke-width=%271%27%20transform=%27translate%280%2C-1%29%27/%3E%3Cpath%20d=%27M22.5%2032.5%20l6.5%206.5%20l13%20-13.5%27%20fill=%27none%27%20stroke=%27%23FFFFFF%27%20stroke-width=%274.6%27%20stroke-linecap=%27round%27%20stroke-linejoin=%27round%27/%3E%3Ccircle%20cx=%2732%27%20cy=%2720%27%20r=%272%27%20fill=%27%23FFFFFF%27%20opacity=%270.85%27/%3E%3Ccircle%20cx=%2726%27%20cy=%2723.5%27%20r=%271.3%27%20fill=%27%23FFFFFF%27%20opacity=%270.6%27/%3E%3Ccircle%20cx=%2738%27%20cy=%2723.5%27%20r=%271.3%27%20fill=%27%23FFFFFF%27%20opacity=%270.6%27/%3E%3C/svg%3E), linear-gradient(135deg,#EAF3FD,#DCEBFB)', label: '专业版 · 保育Agent工作台', desc: '审核制 · 模型链路 / 批量推理 / 数据集回流', badge: 'PRO', badgeCls: 'blue', url: 'pro:' },
          { icon: '🪸', bg: 'linear-gradient(135deg,rgba(61,135,214,0.12),rgba(0,188,212,0.08))', label: '我的认养', desc: '查看珊瑚生长状态与养护建议', badge: '3', url: '/pages/my-adopt/my-adopt' },
          { icon: '🐠', bg: 'linear-gradient(135deg,rgba(0,188,212,0.12),rgba(61,135,214,0.08))', label: '珊瑚水族箱', desc: 'AI拍照识别 · 虚拟水族箱', url: '/pages/aquarium/aquarium' },
          { icon: '🏕', bg: 'linear-gradient(135deg,rgba(255,112,67,0.12),rgba(255,152,0,0.08))', label: '珊瑚夏令营', desc: '成长营 · 专业营 · 领袖营', badge: '热', badgeCls: 'green', url: '/pages/camp/camp' }
        ]
      },
      {
        title: '学习成长',
        items: [
          { icon: '📈', bg: 'linear-gradient(135deg,rgba(76,175,80,0.12),rgba(139,195,74,0.08))', label: '珊瑚成长档案', desc: '记录珊瑚成长轨迹与数据', url: '/pages/growth/growth' },
          { icon: '🏅', bg: 'linear-gradient(135deg,rgba(255,193,7,0.12),rgba(255,152,0,0.08))', label: '我的勋章', desc: '已收集 5/12 枚勋章', url: '/pages/badges/badges' },
          { icon: '📚', bg: 'linear-gradient(135deg,rgba(33,150,243,0.12),rgba(3,169,244,0.08))', label: '科普课堂', desc: '已学习 12 课时 · 继续学习', url: 'switchTab:/pages/knowledge/knowledge' }
        ]
      },
      {
        title: '更多',
        items: [
          { icon: '💬', bg: 'linear-gradient(135deg,rgba(156,39,176,0.12),rgba(186,104,200,0.08))', label: '联系客服', desc: '在线咨询 · 工作日 9:00-18:00', contact: true },
          { icon: 'ℹ️', bg: 'linear-gradient(135deg,rgba(96,125,139,0.12),rgba(120,144,156,0.08))', label: '关于我们', desc: '珊瑚卫士 · 守护海洋珊瑚', url: '/pages/about/about' },
          { icon: '🧹', bg: 'linear-gradient(135deg,rgba(255,112,67,0.12),rgba(255,138,101,0.08))', label: '清除演示数据', desc: '清空本机积分 / 虚拟珊瑚 / 任务 / 评论记录', clear: true }
        ]
      }
    ]
  },

  onLoad() {
    this.setData({ statusBarHeight: (app.globalData && app.globalData.statusBarHeight) || 20 })
    this._loadAvatar()
  },

  onShow() {
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().setData({ selected: 4 })
    }
    this.refreshUser()
    this.loadComments()
  },

  refreshUser() {
    api.getUserProfile().then((u) => {
      this.setData({ user: u })
      app.globalData.userInfo = u
      this._applyAvatar()
    }).catch(() => {})
  },

  loadComments() {
    api.getComments().then((list) => this.setData({ comments: list || [] })).catch(() => {})
  },

  /* ================= 头像编辑（预设海洋头像 + 本地照片，仅存本机） ================= */
  _loadAvatar() {
    let emo = '', url = ''
    try {
      emo = wx.getStorageSync('ls_avatar_emoji') || ''
      url = wx.getStorageSync('ls_avatar_url') || ''
    } catch (e) {}
    this.setData({
      avatarEmoji: emo,
      avatarPresets: ['🌟', '🐬', '🪸', '🐙', '🐠', '🐳', '🦀', '🌊']
    })
    this._avatarUrl = url
    this._applyAvatar()
  },

  _applyAvatar() {
    const url = this._avatarUrl || ''
    const emo = this.data.avatarEmoji || ''
    if (this.data.user) {
      this.setData({ user: Object.assign({}, this.data.user, { avatarUrl: url }) })
    }
  },

  openAvatarModal() {
    this.setData({ avatarModal: true })
  },

  closeAvatarModal() {
    this.setData({ avatarModal: false })
  },

  noop() { /* 阻止冒泡，避免点击面板关闭弹窗 */ },

  onAvatarEmoji(e) {
    const emo = e.currentTarget.dataset.emo || ''
    try { wx.setStorageSync('ls_avatar_emoji', emo); wx.setStorageSync('ls_avatar_url', '') } catch (err) {}
    this._avatarUrl = ''
    this.setData({ avatarEmoji: emo })
    this._applyAvatar()
    this.setData({ avatarModal: false })
    util.toast('头像已更新', 'success')
  },

  /** 自定义照片：H5 用 <input type=file> + canvas 裁圆缩到 256px；小程序用 wx.chooseMedia */
  uploadAvatar() {
    if (typeof document !== 'undefined') {
      const self = this
      const input = document.createElement('input')
      input.type = 'file'
      input.accept = 'image/*'
      input.onchange = function () {
        if (input.files && input.files[0]) self._fileToAvatar(input.files[0])
      }
      input.click()
      return
    }
    if (typeof wx !== 'undefined' && wx.chooseMedia) {
      wx.chooseMedia({
        count: 1,
        mediaType: ['image'],
        success: (res) => {
          const p = res.tempFiles && res.tempFiles[0] && res.tempFiles[0].tempFilePath
          if (!p) return
          try { wx.setStorageSync('ls_avatar_emoji', ''); wx.setStorageSync('ls_avatar_url', p) } catch (err) {}
          this._avatarUrl = p
          this.setData({ avatarEmoji: '' })
          this._applyAvatar()
          this.setData({ avatarModal: false })
          util.toast('头像已更新', 'success')
        }
      })
      return
    }
    util.toast('当前环境不支持上传照片，请点选海洋头像')
  },

  /** H5：读取文件 → canvas 居中裁方 + 压缩为 256px JPEG dataURL（localStorage 可承受） */
  _fileToAvatar(file) {
    const reader = new FileReader()
    reader.onload = () => {
      const img = new Image()
      img.onload = () => {
        const S = 256
        const c = document.createElement('canvas')
        c.width = S; c.height = S
        const ctx = c.getContext('2d')
        const r = Math.min(img.width, img.height)
        ctx.drawImage(img, (img.width - r) / 2, (img.height - r) / 2, r, r, 0, 0, S, S)
        const url = c.toDataURL('image/jpeg', 0.85)
        try { wx.setStorageSync('ls_avatar_emoji', ''); wx.setStorageSync('ls_avatar_url', url) } catch (err) {}
        this._avatarUrl = url
        this.setData({ avatarEmoji: '' })
        this._applyAvatar()
        this.setData({ avatarModal: false })
        util.toast('头像已更新', 'success')
      }
      img.src = reader.result
    }
    reader.readAsDataURL(file)
  },

  onUserTap() {
    if (!app.isLoggedIn()) {
      wx.navigateTo({ url: '/pages/login/login' })
    } else {
      this.setData({ avatarModal: true })
    }
  },

  onSetting() {
    util.toast('设置功能开发中')
  },

  onMessage() {
    util.toast('消息中心开发中')
  },

  /* 菜单跳转（switchTab: 前缀表示 Tab 页；pro: 表示专业版工作台权限入口） */
  onMenuTap(e) {
    const url = e.currentTarget.dataset.url
    if (!url) return
    // pro: 前缀 → 专业版工作台，按审核权限管控
    if (url.indexOf('pro:') === 0) {
      const allowed = api.isPro && api.isPro()
      if (allowed) {
        wx.navigateTo({ url: '/pages/pro/pro' })
      } else {
        wx.navigateTo({ url: '/pages/pro/pro?apply=1' })
      }
      return
    }
    // web: 前缀 → 跳转同源网页端工作台（更精确的专业版识别）
    if (url.indexOf('web:') === 0) {
      const href = url.replace('web:', '')
      if (typeof window !== 'undefined' && window.location) {
        window.location.href = href
      } else if (wx.showModal) {
        wx.showModal({ title: '专业版工作台', content: '请在网页端打开 index.html 使用专业版。', showCancel: false })
      }
      return
    }
    if (url.indexOf('switchTab:') === 0) {
      wx.switchTab({ url: url.replace('switchTab:', '') })
    } else {
      wx.navigateTo({ url })
    }
  },

  /* 联系客服：弹窗给电话，可直接拨打（小程序跳系统拨号，网页版跳 tel: 链接） */
  onContact() {
    const phone = config.SERVICE_PHONE
    wx.showModal({
      title: '联系客服',
      content: '请拨打 ' + phone,
      confirmText: '拨打',
      cancelText: '知道了',
      confirmColor: '#3D87D6',
      success: (res) => {
        if (!res.confirm) return
        wx.makePhoneCall({ phoneNumber: phone })
      }
    })
  },

  /* 退出登录（与官网同一账号体系，token 同步清除） */
  onLogout() {
    wx.showModal({
      title: '退出登录',
      content: '退出后仅清除登录状态，本机演示数据会保留（需要清空请用「清除演示数据」）',
      confirmColor: '#FF7043',
      success: (res) => {
        if (!res.confirm) return
        api.logout().then(() => {
          app.logout()
          this.setData({ user: null })
          this.refreshUser()
          util.toast('已退出登录')
        })
      }
    })
  },

  /* 清除演示数据：把本机 mock 数据清空（积分/虚拟珊瑚/任务/订单/评论） */
  onClearDemo() {
    wx.showModal({
      title: '清除演示数据',
      content: '将清空本机的积分、虚拟珊瑚、任务与评论记录（不可恢复），确定继续？',
      confirmColor: '#FF7043',
      success: (res) => {
        if (!res.confirm) return
        mock.clearDemoData()
        this.setData({ comments: [], commentText: '' })
        this.refreshUser()
        this.loadComments()
        util.toast('演示数据已清空')
      }
    })
  },

  /* ================= 社区评论 ================= */

  onCommentInput(e) {
    this.setData({ commentText: e.detail.value })
  },

  addComment() {
    const text = (this.data.commentText || '').trim()
    if (!text) {
      util.toast('请输入评论内容')
      return
    }
    api.addComment(text).then((list) => {
      this.setData({ comments: list || [], commentText: '' })
      util.toast('发布成功')
    }).catch((e) => util.toast(e.message || '发布失败'))
  },

  onDeleteComment(e) {
    const id = e.currentTarget.dataset.id
    wx.showModal({
      title: '删除评论',
      content: '确定删除这条评论吗？',
      confirmColor: '#FF7043',
      success: (res) => {
        if (!res.confirm) return
        api.deleteComment(id).then((list) => {
          this.setData({ comments: list || [] })
          util.toast('已删除')
        })
      }
    })
  },

  onShareAppMessage() {
    return {
      title: '蓝珊 · 认养一株珊瑚，守护海洋',
      path: '/pages/index/index'
    }
  }
}))
