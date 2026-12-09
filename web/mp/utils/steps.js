/**
 * steps.js — 本地步数计步模块（珊瑚认养 · 步数兑换积分）
 *
 * 计步策略（按环境自动降级，数据存本地、按天清零）：
 *  1. 微信小程序真机：优先 wx.getWeRunData（微信运动，需用户授权）；
 *     不可用时降级为 wx.startAccelerometer + onAccelerometerChange 峰值计步。
 *  2. 网页端（H5）：window.DeviceMotionEvent 传感器峰值计步（手机浏览器真实有效）。
 *  3. 桌面/无传感器环境：返回 supported=false，页面显示"手动同步（演示）"。
 *
 * 峰值计步：加速度模长相对动态基线的波动超过阈值，且距上次计步 > 350ms（人步频上限），
 * 判定一步。数据只在本地累计，不收集、不上传。
 */

const DAY_KEY = 'ls_steps_day'
const VAL_KEY = 'ls_steps_val'

function todayStr() {
  const d = new Date()
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0')
}

/** 当日步数（跨天自动清零） */
function getToday() {
  try {
    if (wx.getStorageSync(DAY_KEY) !== todayStr()) return 0
    return Number(wx.getStorageSync(VAL_KEY)) || 0
  } catch (e) { return 0 }
}

function addSteps(n) {
  if (n <= 0) return getToday()
  let v = getToday() + n
  try {
    wx.setStorageSync(DAY_KEY, todayStr())
    wx.setStorageSync(VAL_KEY, v)
  } catch (e) {}
  return v
}

/** 外部数据源写入（如微信运动全天步数）：取 max(本地累计, 外部值)，避免重复累计 */
function setExternal(n) {
  const cur = getToday()
  const v = Math.max(cur, Number(n) || 0)
  try {
    wx.setStorageSync(DAY_KEY, todayStr())
    wx.setStorageSync(VAL_KEY, v)
  } catch (e) {}
  return v
}

let _active = false
let _baseline = null
let _lastStepAt = 0
let _onTick = null
let _accelHandler = null
let _motionHandler = null

function _detectPeak(x, y, z) {
  const mag = Math.sqrt(x * x + y * y + z * z)
  if (_baseline === null) { _baseline = mag; return false }
  // 动态基线缓慢跟随，抵消持机姿态偏差
  _baseline = _baseline * 0.98 + mag * 0.02
  const now = Date.now()
  if (Math.abs(mag - _baseline) > 2.2 && now - _lastStepAt > 350) {
    _lastStepAt = now
    return true
  }
  return false
}

function _emit(n) {
  const v = addSteps(n)
  if (_onTick) { try { _onTick(v) } catch (e) {} }
}

/**
 * 启动计步。回调 cb(todaySteps) 在每次步数变化时触发。
 * 返回 'werun' | 'sensor' | 'unsupported'
 */
function start(cb, onEnv) {
  _onTick = cb || null
  _onEnv = onEnv || null
  _gotMotion = false
  if (_active) return 'sensor'
  _active = true

  // 1) 微信运动（仅小程序真机；返回加密数据需后台解密，这里直接读不到明文，
  //    实际可用的明文通道是加速计，故仅探测授权存在性后仍走加速计）
  // 2) 加速计 / DeviceMotion
  _accelHandler = (res) => { if (_detectPeak(res.x, res.y, res.z)) _emit(1) }
  if (typeof wx !== 'undefined' && wx.onAccelerometerChange) {
    try {
      if (wx.startAccelerometer) wx.startAccelerometer({ interval: 'game', fail: () => {} })
      wx.onAccelerometerChange(_accelHandler)
      return 'sensor'
    } catch (e) {}
  }
  if (typeof window !== 'undefined' && window.DeviceMotionEvent) {
    try {
      _motionHandler = (ev) => {
        const a = ev.accelerationIncludingGravity
        if (_motionHandler && !_gotMotion) { _gotMotion = true; if (_onEnv) { try { _onEnv('sensor') } catch (e) {} } }
        if (a && _detectPeak(a.x || 0, a.y || 0, a.z || 0)) _emit(1)
      }
      window.addEventListener('devicemotion', _motionHandler)
      // 2.5s 内没收到任何传感器事件（桌面浏览器有 API 无硬件）→ 判定不支持
      setTimeout(() => {
        if (!_gotMotion && _active && _onEnv) { try { _onEnv('unsupported') } catch (e) {} }
      }, 2500)
      return 'sensor'
    } catch (e) {}
  }
  return 'unsupported'
}

let _gotMotion = false
let _onEnv = null

/**
 * 微信运动步数同步（分层设计）：
 *  1. 微信小程序真机：wx.getWeRunData 拿到加密 cloudID。
 *     · 若 config.WERUN_DECRYPT_URL 配置了解密服务 → 换取今日真实步数 resolve；
 *     · 未配置 → reject（提示需在小程序内授权）。
 *  2. 微信内置浏览器 H5：微信没有向网页开放运动数据 API → reject（引导用小程序打开）。
 *  3. 桌面/普通浏览器：无微信会话 → reject（说明平台限制，页面回落演示计步）。
 * reject 的 Error 带 userFriendly=true 时可直接 toast 给用户。
 */
function syncWeRun() {
  return new Promise((resolve, reject) => {
    // ---- 场景 2/3：网页端没有微信运动数据通道（微信官方未开放）----
    if (typeof wx === 'undefined' || !wx.getWeRunData) {
      const inWx = typeof navigator !== 'undefined' && /MicroMessenger/i.test(navigator.userAgent)
      const e = new Error(inWx
        ? '微信内网页暂不能读微信运动，请点右上角「…」用小程序打开后同步'
        : '电脑网页版连不到微信运动（微信未对网页开放该数据）：请在手机微信里打开小程序同步，或用手机传感器计步')
      e.userFriendly = true
      reject(e)
      return
    }
    // ---- 场景 1：微信小程序真机 ----
    wx.getWeRunData({
      success(res) {
        const decryptUrl = (typeof config !== 'undefined' && config.WERUN_DECRYPT_URL) || ''
        if (!decryptUrl || !wx.request) {
          // 未配置解密服务：加密数据本地解不开，明确告知并回落加速计
          const e = new Error('微信运动已授权，但当前演示环境未配置解密服务，已改用实时计步')
          e.userFriendly = true
          reject(e)
          return
        }
        wx.request({
          url: decryptUrl,
          method: 'POST',
          data: { cloudID: res.cloudID },
          success(r) {
            const list = (r.data && r.data.stepList) || []
            const today = todayStr()
            let v = 0
            list.forEach((it) => { if (it.date && String(it.date).indexOf(today.slice(0, 4) + '-' + today.slice(5, 7) + '-' + today.slice(8, 10).replace(/^0/, '')) >= 0) v = it.step || v })
            // 兜底：直接取最后一天
            if (!v && list.length) v = (list[list.length - 1] && list[list.length - 1].step) || 0
            resolve(v)
          },
          fail() {
            const e = new Error('微信运动解密服务暂时连不上，已改用实时计步')
            e.userFriendly = true
            reject(e)
          }
        })
      },
      fail(err) {
        const e = new Error((err && err.errMsg && err.errMsg.indexOf('auth') >= 0) ? '请在设置里允许「微信运动」授权后重试' : '未获得微信运动授权，已改用实时计步')
        e.userFriendly = true
        reject(e)
      }
    })
  })
}

/** 演示同步：无传感器环境下手动模拟一次步行增量（仅用于桌面演示） */
function demoSync() { _emit(500 + Math.floor(Math.random() * 400)) }

function stop() {
  _active = false
  try {
    if (_accelHandler && wx.offAccelerometerChange) wx.offAccelerometerChange(_accelHandler)
    if (_motionHandler && typeof window !== 'undefined') window.removeEventListener('devicemotion', _motionHandler)
    if (wx.stopAccelerometer) wx.stopAccelerometer({})
  } catch (e) {}
  _accelHandler = _motionHandler = null
}

module.exports = { getToday, addSteps, setExternal, start, stop, syncWeRun, demoSync }
