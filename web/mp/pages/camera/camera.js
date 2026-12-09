/**
 * 实时海景 / 监测接入页（第20轮真实摄像头架构）
 * ------------------------------------------------------------------
 * 三种模式（真实接入优先）：
 *  stream 接入真实摄像头（默认）：按品牌预设生成 RTSP 地址
 *         （海康威视 / 大华 / TP-Link / 宇视 / 通用 RTSP / RTMP 推流 / HTTP-MJPEG），
 *         服务端验证拉流 → 绑定 → 惰性拉帧 AI 识别；
 *         命中棘冠海星（珊瑚天敌）由服务端自动写入南海联防监测库。
 *  video  上传视频做多目标 AI 识别（/analyze_video 抽帧分析）；
 *         命中天敌时前端静默自动上报（source=video_auto）。
 *  live   演示海景（标注"演示"，仅作界面展示）。
 * 数据闭环：识别结果与影像统一回流至监测数据库（monitor.db），
 *           作为语料进化（v9+ 增量训练）的数据源。
 */
const util = require('../../utils/util.js')
const mock = require('../../utils/mock.js')
const api = require('../../utils/api.js')

const pageI18n = require('../../utils/page-i18n.js')

/** 真实摄像头品牌 RTSP 预设（厂商官方文档地址格式）
 *  {u}=账号 {p}=密码 {ip}=设备IP {port}=RTSP端口 */
const BRAND_PRESETS = [
  { key: 'hikvision', label: '海康威视', port: 554,
    tpl: 'rtsp://{u}:{p}@{ip}:{port}/Streaming/Channels/101',
    hint: '主码流通道 101；球机/多目设备改 201/301' },
  { key: 'dahua', label: '大华', port: 554,
    tpl: 'rtsp://{u}:{p}@{ip}:{port}/cam/realmonitor?channel=1&subtype=0',
    hint: 'subtype=0 主码流，=1 子码流（带宽小）' },
  { key: 'tplink', label: 'TP-Link', port: 554,
    tpl: 'rtsp://{u}:{p}@{ip}:{port}/stream1',
    hint: 'VIGI / TL-IPC 系列；stream2 为子码流' },
  { key: 'uniview', label: '宇视', port: 554,
    tpl: 'rtsp://{u}:{p}@{ip}:{port}/media/video1',
    hint: 'video1 主码流，video2 子码流' },
  { key: 'onvif', label: 'ONVIF 通用', port: 554,
    tpl: 'rtsp://{u}:{p}@{ip}:{port}/onvif1',
    hint: '绝大多数 ONVIF 摄像机默认路径' },
  { key: 'rtmp', label: 'RTMP 推流', port: 1935,
    tpl: 'rtmp://{ip}:{port}/live/stream',
    hint: '手机 App / 无人机向流媒体服务器推流' },
  { key: 'mjpeg', label: 'HTTP-MJPEG', port: 8080,
    tpl: 'http://{ip}:{port}/video',
    hint: '家用相机 Web 端口直出 MJPEG 流' }
]

Page(pageI18n.wrap({
  data: {
    d: null,
    mode: 'stream',        // stream | video | live（真实接入优先）

    brands: BRAND_PRESETS.map((b, i) => ({ key: b.key, label: b.label, idx: i })),
    brandIdx: 0,
    camName: '',
    camIp: '',
    camPort: '',           // 留空用品牌默认
    camUser: '',
    camPass: '',
    rtspPreview: '',       // 自动拼接出的流地址（实时预览）

    // video 模式
    videoBusy: false,
    videoProgress: '',
    videoResult: null,     // { sampled, counts:[{name,count}], peakText }
    videoAlert: null,

    // stream 模式（已绑定列表 + 拉帧识别）
    camUrl: '',
    cameras: [],
    camBusy: false,
    camProgress: '',
    camStatus: null,       // { grabbedAt, summaryText, counts }
    camAlert: null,
    camError: '',
    camId: ''
  },

  onLoad() {
    this.setData({ d: mock.cameraData })
    this.refreshCams()
  },

  onRefresh() {
    wx.showLoading({ title: '刷新中...', mask: true })
    setTimeout(() => {
      wx.hideLoading()
      util.toast('画面已刷新')
    }, 800)
  },

  /* ---------- 模式切换 ---------- */
  setMode(e) {
    const mode = e.currentTarget.dataset.mode
    this.setData({ mode })
    if (mode === 'stream') this.refreshCams()
  },

  /* ---------- 真实摄像头接入：品牌预设 + 地址自动拼接 ---------- */
  onBrandTap(e) {
    const idx = Number(e.currentTarget.dataset.idx) || 0
    this.setData({ brandIdx: idx, rtspPreview: this.buildUrl(idx) })
  },
  onCamName(e) { this.setData({ camName: e.detail.value }) },
  onCamIp(e) {
    this.setData({ camIp: e.detail.value, rtspPreview: this.buildUrl(this.data.brandIdx, e.detail.value) })
  },
  onCamPort(e) {
    this.setData({ camPort: e.detail.value, rtspPreview: this.buildUrl(this.data.brandIdx, null, e.detail.value) })
  },
  onCamUser(e) {
    this.setData({ camUser: e.detail.value, rtspPreview: this.buildUrl(this.data.brandIdx) })
  },
  onCamPass(e) {
    this.setData({ camPass: e.detail.value, rtspPreview: this.buildUrl(this.data.brandIdx) })
  },

  /** 按品牌模板拼流地址；generic/rtmp/mjpeg 允许直接填完整地址 */
  buildUrl(idx, ipOverride, portOverride) {
    const b = BRAND_PRESETS[idx] || BRAND_PRESETS[0]
    const d = this.data
    const ip = ipOverride !== undefined && ipOverride !== null ? ipOverride : d.camIp
    const port = portOverride !== undefined && portOverride !== null
      ? portOverride : (d.camPort || b.port)
    const u = d.camUser || 'admin'
    const p = d.camPass || ''
    return b.tpl.replace('{u}', encodeURIComponent(u))
                .replace('{p}', encodeURIComponent(p))
                .replace('{ip}', ip || '<设备IP>')
                .replace('{port}', port)
  },

  brandHint() {
    return (BRAND_PRESETS[this.data.brandIdx] || {}).hint || ''
  },

  refreshCams() {
    api.cameraList()
      .then((items) => this.setData({ cameras: items }))
      .catch(() => {})
  },

  /** 绑定并验证：服务端 probe 会真的开流抓一帧，失败返回错误原因 */
  bindCamera() {
    const name = this.data.camName.trim()
    const url = this.data.rtspPreview.replace('<设备IP>', '').trim()
    if (!name) { util.toast('请给摄像头起个名字'); return }
    if (!this.data.camIp.trim()) { util.toast('请填写摄像头 IP 地址'); return }
    if (!/^rtsp|rtmp|http/i.test(url)) { util.toast('流地址未就绪：请检查 IP / 端口'); return }
    this.setData({ camBusy: true, camError: '' })
    api.cameraBind({ name, url })
      .then((r) => {
        this.setData({ camBusy: false })
        if (r.ok) {
          util.toast('绑定成功：' + (r.probe || '已验证拉流'))
          this.setData({ camName: '', camIp: '', camPort: '', camUser: '', camPass: '', rtspPreview: '' })
          this.refreshCams()
        } else {
          const msg = r.error || '拉流验证失败'
          this.setData({ camError: '验证失败：' + msg + '（请核对 IP / 账号密码 / RTSP 端口是否已在路由器放行）' })
        }
      })
      .catch((e) => {
        this.setData({ camBusy: false, camError: (e && e.message) || '绑定失败' })
      })
  },

  unbindCamera(e) {
    const id = e.currentTarget.dataset.id
    wx.showModal({
      title: '解除绑定',
      content: '确定解绑这个摄像头吗？',
      success: (res) => {
        if (!res.confirm) return
        api.cameraUnbind(id).then(() => {
          util.toast('已解绑')
          this.refreshCams()
          if (this.data.camId === id) this.setData({ camStatus: null, camAlert: null, camError: '', camId: '' })
        }).catch(() => util.toast('解绑失败'))
      }
    })
  },

  /** 拉最新帧并 AI 识别（服务端惰性拉流，命中天敌自动写监测库） */
  viewCam(e) {
    const id = e.currentTarget.dataset.id
    this.setData({ camBusy: true, camError: '', camStatus: null, camAlert: null, camId: id,
                   camProgress: '正在拉取最新画面并 AI 识别（约 5-20 秒）…' })
    api.cameraStatus(id)
      .then((r) => {
        if (!r.ok) {
          this.setData({ camBusy: false, camProgress: '', camError: r.error || '拉流失败' })
          return
        }
        this.setData({
          camBusy: false, camProgress: '',
          camStatus: { grabbedAt: r.grabbedAt, summaryText: r.summary && r.summary.text,
                       counts: this.countDets(r.detections) },
          camAlert: this.extractAlert(r)
        })
      })
      .catch((e) => {
        this.setData({ camBusy: false, camProgress: '',
                       camError: (e && e.message) || '识别失败' })
      })
  },

  /* ---------- 视频识别 ---------- */
  chooseVideo() {
    if (this.data.videoBusy) return
    wx.chooseMedia({
      count: 1,
      mediaType: ['video'],
      maxDuration: 60,
      sourceType: ['album', 'camera'],
      success: (res) => {
        const f = res.tempFiles && res.tempFiles[0]
        if (!f) return
        this.runVideo(f.tempFilePath)
      }
    })
  },

  runVideo(filePath) {
    this.setData({ videoBusy: true, videoResult: null, videoAlert: null,
                   videoProgress: '正在上传视频并抽帧识别（约 10-60 秒）…' })
    api.analyzeVideo(filePath, { fps: 1, maxFrames: 30 })
      .then((r) => {
        const counts = Object.keys(r.overall && r.overall.counts || {})
          .map((k) => ({ name: k, count: r.overall.counts[k] }))
          .sort((a, b) => b.count - a.count)
        this.setData({
          videoBusy: false,
          videoProgress: '',
          videoResult: {
            sampled: r.video && r.video.sampled,
            counts,
            peakText: (r.overall && r.overall.peakText) || ''
          },
          videoAlert: this.extractAlert(r)
        })
        this._autoReportVideo(r)
      })
      .catch((e) => {
        this.setData({ videoBusy: false, videoProgress: '',
                       videoResult: null, videoAlert: null })
        util.toast((e && e.message) || '视频识别失败')
      })
  },

  /** 视频模式命中天敌 → 静默自动上报（服务端 /analyze_video 不写库，由前端补记） */
  _autoReportVideo(r) {
    try {
      const counts = (r.overall && r.overall.counts) || {}
      const n = counts['crown-of-thorns starfish'] || 0
      if (!n) return
      if (this._videoReported) return
      this._videoReported = 1
      api.cotsReport({
        count: n, source: 'video_auto',
        site: '视频识别',
        note: 'AI 视频自动上报：检出棘冠海星 ' + n + ' 处'
      }).then(() => util.toast('天敌命中已自动上报南海联防监测'))
        .catch(() => {})
    } catch (e) { /* 附加能力，失败不影响识别 */ }
  },

  /* ---------- 公共 ---------- */
  countDets(dets) {
    const m = {}
    ;(dets || []).forEach((d) => {
      const n = d.coralType || d.clsName || '目标'
      m[n] = (m[n] || 0) + 1
    })
    return Object.keys(m).map((k) => ({ name: k, count: m[k] }))
      .sort((a, b) => b.count - a.count)
  },

  extractAlert(r) {
    if (r && r.predatorAlert) return r.predatorAlert
    const counts = (r && r.overall && r.overall.counts) || {}
    const cots = counts['crown-of-thorns starfish']
      || counts['棘冠海星·珊瑚天敌'] || 0
    if (cots > 0) {
      return {
        count: cots,
        title: '⚠ 珊瑚天敌警告：检出棘冠海星',
        text: '棘冠海星（长棘海星）是珊瑚礁头号天敌，爆发期单只每周可啃食约 478 cm² 珊瑚组织。',
        advice: '勿徒手接触（棘刺有毒）；本次命中已自动记录，纳入南海联防监测。'
      }
    }
    return null
  },

  onShareAppMessage() {
    return {
      title: '蓝珊 · 海洋修复区实时海景',
      path: '/pages/index/index'
    }
  }
}))
