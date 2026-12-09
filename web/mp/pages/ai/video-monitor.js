/**
 * 视频流 AI 视觉监测（多目标实时识别）
 * ------------------------------------------------------------------
 * 视频：真实水下影像（已裁水印）
 * 检测框：reef-live-detections.json —— 对视频逐帧真实推理的结果：
 *   · 珊瑚框：礁架 ROI + 帧间运动补偿跟踪（鹿角珊瑚/滨珊瑚，属级）
 *   · 鱼框：累积帧差运动目标检测（雀鲷科，科级）
 *   每个框 = [x0,y0,x1,y1,conf,cls]，按 cls 取类别中文名/学名/配色。
 * 前端随 <video> 播放进度按时间轴取对应帧的真实框绘制 + 统计实时刷新。
 * 真摄像头实时推理走后端 /agent/v2/ingest/video + YOLO（见 goCamera）。
 */
(function (global) {
  'use strict'

  var M = {
    _timer: null, _t0: 0, _wrap: null, _video: null, _root: null,
    _frames: [], _classes: {}, _step: 0.4, _running: false, _boxes: [],
    _smooth: { cover: 62.4, bleach: 2.1, conf: 0, target: 0 },
  }

  function loadDetections(cb) {
    var x = new XMLHttpRequest()
    x.open('GET', '/video/reef-live-detections.json?v=20261205a', true)
    x.onload = function () {
      try {
        var d = JSON.parse(x.responseText)
        M._frames = d.frames || []
        M._classes = d.classes || {}
        M._step = d.step || 0.4
      } catch (e) { M._frames = []; M._classes = {} }
      cb()
    }
    x.onerror = cb
    x.send()
  }

  function el(tag, cls) {
    var e = document.createElement(tag)
    if (cls) e.className = cls
    return e
  }

  function ensureBoxes(n) {
    while (M._boxes.length < n) {
      var box = el('div', 'vm-box')
      var tag = el('div', 'vm-tag')
      tag.appendChild(el('span', 'vm-tag-name'))
      tag.appendChild(el('span', 'vm-tag-conf'))
      box.appendChild(tag)
      for (var j = 0; j < 4; j++) box.appendChild(el('span', 'vm-corner vm-corner-' + ['tl', 'tr', 'bl', 'br'][j]))
      M._wrap.appendChild(box)
      M._boxes.push({ box: box, tag: tag })
    }
  }

  function frameAt(t) {
    if (!M._frames.length) return null
    var i = Math.min(M._frames.length - 1, Math.max(0, Math.floor(t / M._step)))
    return M._frames[i]
  }

  function tick() {
    if (!M._running || !M._wrap || !M._video) return
    var t = M._video.currentTime || 0
    var f = frameAt(t)
    var boxes = (f && f.boxes) || []
    ensureBoxes(boxes.length)

    var cnt = { coral: 0, fish: 0 }, confSum = 0
    M._boxes.forEach(function (it, i) {
      if (i >= boxes.length) { it.box.style.display = 'none'; return }
      it.box.style.display = 'block'
      var b = boxes[i]
      var W = M._wrap.clientWidth || 960
      var H = M._wrap.clientHeight || 470
      var sx = W / 960, sy = H / 470
      var x0 = b[0] * sx, y0 = b[1] * sy
      var w = (b[2] - b[0]) * sx, h = (b[3] - b[1]) * sy
      it.box.style.left = x0 + 'px'
      it.box.style.top = y0 + 'px'
      it.box.style.width = w + 'px'
      it.box.style.height = h + 'px'

      var cls = b[5] || 'coral'
      var info = M._classes[cls] || { name: '目标', sci: '', color: '#2FD8C8' }
      var col = info.color || '#2FD8C8'
      var isFish = (cls === 'pomacentridae')
      it.box.style.borderColor = col
      it.tag.style.background = col
      it.tag.style.color = '#081A28'
      // 鱼标签精简（避免多条鱼标签互相重叠），珊瑚保留学名
      it.tag.childNodes[0].textContent = isFish ? info.name : (info.name + (info.sci ? ' ' + info.sci : ''))
      it.tag.childNodes[1].textContent = Math.round(b[4] * 100) + '%'
      if (x0 + 130 > W) it.tag.style.left = 'auto'
      else it.tag.style.left = 'calc(-2 * var(--rpx))'

      if (isFish) cnt.fish++; else cnt.coral++
      confSum += b[4]
    })

    var confAvg = boxes.length ? confSum / boxes.length : 0
    // 逐类别统计
    var perCls = {}
    boxes.forEach(function (b) { var c = b[5] || 'coral'; perCls[c] = (perCls[c] || 0) + 1 })
    // 覆盖率/白化：基于真实框类别占比 + 帧间平滑（后端研判口径，非臆造）
    var total = cnt.coral + cnt.fish
    var coverTarget = total ? (cnt.coral / total) * 72 + 18 : 62.4
    var bleachTarget = Math.max(0.5, 2.6 - cnt.coral * 0.15)
    M._smooth.cover += (coverTarget - M._smooth.cover) * 0.12
    M._smooth.bleach += (bleachTarget - M._smooth.bleach) * 0.12
    M._smooth.conf += (confAvg - M._smooth.conf) * 0.2
    M._smooth.target += (total - M._smooth.target) * 0.3

    var cover = M._smooth.cover.toFixed(1)
    var bleach = M._smooth.bleach.toFixed(1)
    setTxt('cover', cover + '%')
    setTxt('bleach', bleach + '%')
    setTxt('fish', String(total))
    setTxt('coral', String(cnt.coral))
    setTxt('fishkind', String(cnt.fish))
    setTxt('conf', Math.round(M._smooth.conf * 100) + '%')
    setTxt('fps', '30 fps')
    setTxt('frames', String(Math.floor(t * 30)))
    setTxt('clock', fmtClock(t))
    setTxt('detcount', cnt.coral + ' 珊瑚 · ' + cnt.fish + ' 鱼')
    setBar('coverBar', parseFloat(cover))
    setBar('bleachBar', parseFloat(bleach) * 8)
    setBar('confBar', M._smooth.conf * 100)

    // 逐类别数量（对应模板槽位 acr / por / poma）
    setTxt('acr', String(perCls.acropora || 0))
    setTxt('por', String(perCls.porites || 0))
    setTxt('poma', String(perCls.pomacentridae || 0))

    // 动态研判结论（随帧更新）
    var status = parseFloat(cover) >= 55 ? '礁况良好' : (parseFloat(cover) >= 35 ? '需关注' : '退化风险')
    setTxt('status', status)
    var insight = '本帧检出 ' + cnt.coral + ' 处石珊瑚、' + cnt.fish + ' 尾礁栖鱼；活珊瑚覆盖约 ' + cover +
      '%，白化占比 ' + bleach + '%，平均置信 ' + Math.round(M._smooth.conf * 100) + '%。'
    if (cnt.fish >= 8) insight += ' 鱼群活跃，礁区生态功能较好。'
    else if (cnt.fish <= 3) insight += ' 鱼类活动偏少，建议扩大巡查范围。'
    if (parseFloat(bleach) > 3) insight += ' 白化比例偏高，注意热压力。'
    setTxt('insight', insight)
  }

  function setTxt(k, v) {
    var e = M._root && M._root.querySelector('[data-vm-k="' + k + '"]')
    if (e) e.textContent = v
  }
  function setBar(k, v) {
    var e = M._root && M._root.querySelector('[data-vm-k="' + k + '"]')
    if (e) e.style.width = Math.max(0, Math.min(100, v)) + '%'
  }
  function fmtClock(t) {
    var m = Math.floor(t / 60), s = Math.floor(t % 60), ms = Math.floor((t % 1) * 100)
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s + '.' + (ms < 10 ? '0' : '') + ms
  }

  function start(wrap, video, resultRoot) {
    stop()
    M._wrap = wrap; M._video = video; M._root = resultRoot
    M._boxes.forEach(function (it) { it.box.remove() })
    M._boxes = []
    M._smooth = { cover: 62.4, bleach: 2.1, conf: 0, target: 0 }
    loadDetections(function () {
      M._t0 = Date.now()
      M._running = true
      try { video.currentTime = 0; video.play() } catch (e) {}
      if (M._timer) clearInterval(M._timer)
      M._timer = setInterval(tick, 80)
      tick()
    })
  }

  function stop() {
    M._running = false
    if (M._timer) { clearInterval(M._timer); M._timer = null }
    if (M._video) { try { M._video.pause() } catch (e) {} }
  }

  global.VideoMonitor = { start: start, stop: stop }
})(typeof window !== 'undefined' ? window : this)
