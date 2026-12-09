/**
 * 蓝珊 · 多元输入框（AI 识别页）
 * 在上传图片区域下方注入一个悬浮输入条：
 *   📎 图片/文件   🎤 语音   ⌨️ 文字  → 一并发送给 /agent/v2/chat
 * 完全独立模块，不改现有模板，由 ai-mp.js 引导加载。
 */
(function () {
  'use strict'
  if (window.__bluesanMultiInput) return
  window.__bluesanMultiInput = true

  var API_BASE = ''
  try {
    var cfg = require('../../utils/config.js')
    API_BASE = (cfg.CORAL_API || '').replace(/\/$/, '')
  } catch (e) {}
  // 豆包式语音交互（共用模块）；拿到真实 base 后同步给语音模块
  var VOICE = window.CoralVoice || null
  function getBase() { return API_BASE }
  var _api = null
  try { _api = require('../../utils/api.js') } catch (e) {}
  function refreshBase() {
    if (_api && _api.resolveApiBase) {
      try { _api.resolveApiBase().then(function (b) {
        if (b) { API_BASE = String(b).replace(/\/$/, ''); if (VOICE) VOICE.setBase(API_BASE) }
      }) } catch (e) {}
    } else if (VOICE) VOICE.setBase(API_BASE)
  }

  var STYLE = `
.mi-bar{position:fixed;left:50%;transform:translateX(-50%);bottom:76px;width:min(94vw,460px);
 z-index:8500;background:rgba(255,255,255,.97);border:1px solid #d6e6f5;border-radius:22px;
 box-shadow:0 6px 24px rgba(11,83,148,.18);padding:7px 10px 7px 14px;display:flex;align-items:center;gap:6px}
.mi-input{flex:1;min-width:0;border:0;outline:0;background:transparent;font-size:13px;color:#1a2b3c}
.mi-input::placeholder{color:#9aabba}
.mi-btn{width:32px;height:32px;border:0;border-radius:50%;background:#eaf3fb;color:#0B5394;
 font-size:15px;cursor:pointer;display:flex;align-items:center;justify-content:center;flex-shrink:0}
.mi-btn:active{background:#d6e9f8}
.mi-send{background:#0B5394;color:#fff}
.mi-rec{background:#ffe9e9;color:#d32f2f;animation:miPulse 1s infinite}
@keyframes miPulse{50%{opacity:.5}}
.mi-preview{position:fixed;left:50%;transform:translateX(-50%);bottom:122px;width:min(94vw,460px);
 z-index:8500;background:#fff;border:1px solid #d6e6f5;border-radius:14px;padding:8px 12px;
 box-shadow:0 4px 16px rgba(11,83,148,.12);display:none;font-size:12px;color:#5a6b7b}
.mi-preview.on{display:block}
.mi-preview img{max-height:60px;max-width:80px;border-radius:6px;vertical-align:middle;margin-right:6px}
.mi-files{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.mi-file{background:#eaf3fb;border-radius:8px;padding:3px 8px;font-size:11px;color:#0B5394}
.mi-thumb{position:relative;display:inline-block;margin-right:6px}
.mi-thumb img{max-height:58px;max-width:76px;border-radius:6px;display:block}
.mi-del{position:absolute;right:-5px;top:-5px;width:18px;height:18px;line-height:16px;text-align:center;
 border-radius:50%;background:#d32f2f;color:#fff;font-size:12px;cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.25)}
.mi-tools{position:fixed;left:50%;transform:translateX(-50%);bottom:122px;width:min(94vw,460px);
 z-index:8502;background:#fff;border:1px solid #d6e6f5;border-radius:16px;
 box-shadow:0 8px 28px rgba(11,83,148,.18);padding:12px;display:none;grid-template-columns:repeat(4,1fr);gap:8px}
.mi-tools.on{display:grid}
.mi-tool{display:flex;flex-direction:column;align-items:center;gap:5px;padding:9px 2px;border:0;border-radius:12px;
 background:#F6FAFE;color:#1a2b3c;font-size:11px;cursor:pointer}
.mi-tool i{font-style:normal;font-size:24px}
.mi-tool:active{background:#dcecfa}
.mi-tool.calling{background:#ffe9e9;color:#d32f2f}
.mi-panel{position:fixed;left:50%;transform:translateX(-50%);bottom:124px;width:min(94vw,460px);
 max-height:55vh;overflow-y:auto;z-index:8499;background:#fff;border:1px solid #d6e6f5;border-radius:16px;
 box-shadow:0 8px 32px rgba(11,83,148,.2);padding:14px;display:none;font-size:13px;line-height:1.7;color:#1a2b3c}
.mi-panel.on{display:block}
.mi-panel h4{margin:0 0 8px;color:#0B5394;font-size:14px}
.mi-msg{background:#f2f7fc;border-radius:10px;padding:9px 11px;margin:7px 0;white-space:pre-wrap;word-break:break-all}
.mi-src-top{background:linear-gradient(180deg,#eef5ff,#f8fbff);border:1px solid #d5e6fa;border-radius:10px;padding:8px 10px;margin:7px 0}
.mi-src-h{font-size:11px;font-weight:700;color:#2b6cb0;margin-bottom:6px}
.mi-src-list{display:flex;flex-direction:column;gap:4px;max-height:120px;overflow-y:auto}
.mi-src{display:flex;align-items:center;gap:6px;font-size:11px;color:#0B5394;text-decoration:none;background:#fff;border:1px solid #dbe9f8;border-radius:7px;padding:4px 7px}
a.mi-src:hover{border-color:#7db3ea;text-decoration:none}
.mi-src-i{flex:none;width:16px;height:16px;line-height:16px;text-align:center;border-radius:50%;background:#3D87D6;color:#fff;font-size:10px}
.mi-src em{margin-left:auto;font-style:normal;font-size:9px;color:#6a86a3;background:#eef4fb;border-radius:5px;padding:1px 5px}
.mi-close{float:right;cursor:pointer;color:#9aabba;font-size:16px}
.mi-status{font-size:11px;color:#8a99a8;margin-left:4px}
/* 蓝珊精灵：住在输入框里的在线伙伴，会眨眼、挥手、思考、开心、难过 */
.mi-buddy{position:relative;width:38px;height:38px;flex:none;border-radius:50%;
 background:radial-gradient(circle at 50% 28%,#eaf7ff,#c8e6fb 72%);
 box-shadow:0 2px 8px rgba(11,83,148,.22),inset 0 0 0 2px #fff;cursor:pointer;
 animation:miBuddyIdle 4.2s ease-in-out infinite}
.mi-buddy img{width:100%;height:100%;object-fit:cover;object-position:50% 20%;border-radius:50%;display:block}
.mi-mood{position:absolute;right:-3px;bottom:-3px;font-size:14px;line-height:1;
 background:#fff;border-radius:50%;padding:2px;box-shadow:0 1px 4px rgba(0,0,0,.16)}
.mi-buddy.mi-think{animation:miThink 1.1s ease-in-out infinite}
.mi-buddy.mi-happy{animation:miHappy .65s ease-in-out 3}
.mi-buddy.mi-sad{animation:miSad 1.6s ease-in-out 2}
.mi-buddy.mi-wave{animation:miWave 1.1s ease-in-out 2}
.mi-buddy.mi-blink img{animation:miBlink .35s ease-in-out}
@keyframes miBuddyIdle{0%,100%{transform:translateY(0) rotate(-2deg)}50%{transform:translateY(-3px) rotate(2deg)}}
@keyframes miThink{0%,100%{transform:rotate(-8deg) scale(.96)}50%{transform:rotate(8deg) scale(1.04)}}
@keyframes miHappy{0%,100%{transform:translateY(0) scale(1)}40%{transform:translateY(-9px) scale(1.08)}}
@keyframes miSad{0%,100%{transform:translateY(0) rotate(0)}50%{transform:translateY(3px) rotate(-6deg)}}
@keyframes miWave{0%,100%{transform:rotate(0)}30%{transform:rotate(-16deg)}70%{transform:rotate(16deg)}}
@keyframes miBlink{0%,100%{filter:none}50%{filter:brightness(1.12)}}
.mi-tip{position:fixed;left:50%;transform:translateX(-50%);bottom:124px;width:min(88vw,420px);
 z-index:8501;background:#fff;border:1px solid #d6e6f5;border-radius:14px;padding:7px 12px;
 box-shadow:0 5px 18px rgba(11,83,148,.16);font-size:11.5px;color:#365a78;line-height:1.6;
 opacity:0;transition:opacity .35s;pointer-events:none}
.mi-tip.on{opacity:1}
.mi-tip::after{content:'';position:absolute;left:30px;bottom:-7px;width:12px;height:12px;
 background:#fff;border-right:1px solid #d6e6f5;border-bottom:1px solid #d6e6f5;transform:rotate(45deg)}
`
  var st = document.createElement('style')
  st.textContent = STYLE
  document.head.appendChild(st)

  // 状态
  var files = []
  var recording = false
  var renderer = null

  function isOnAiPage() {
    return /ai|identify|knowledge/.test(location.pathname + location.hash) ||
           !!document.querySelector('.ai-upload-area, .ai-preview-container')
  }

  // 构建 UI
  function build() {
    if (document.getElementById('miBar')) return
    var bar = document.createElement('div')
    bar.id = 'miBar'
    bar.className = 'mi-bar'
    bar.innerHTML =
      '<span class="mi-buddy" id="miBuddy" title="蓝珊精灵 · 点我通话"><img src="./assets/mascot.png" alt="蓝珊精灵"/><span class="mi-mood" id="miMood">😊</span></span>' +
      '<button class="mi-btn" id="miMic" title="按住说话">🎤</button>' +
      '<input class="mi-input" id="miText" placeholder="发消息或按住说话" />' +
      '<span class="mi-status" id="miStatus"></span>' +
      '<button class="mi-btn" id="miCall" title="打电话">📞</button>' +
      '<button class="mi-btn" id="miMore" title="更多">⋯</button>' +
      '<button class="mi-btn mi-send" id="miSend" title="发送">➤</button>'
    document.body.appendChild(bar)

    var tools = document.createElement('div')
    tools.id = 'miTools'
    tools.className = 'mi-tools'
    tools.innerHTML =
      '<button class="mi-tool" id="miToolCam"><i>📷</i>相机</button>' +
      '<button class="mi-tool" id="miToolAlbum"><i>🖼️</i>相册</button>' +
      '<button class="mi-tool" id="miToolFile"><i>📎</i>文件</button>' +
      '<button class="mi-tool" id="miToolCall"><i>📞</i>打电话</button>'
    document.body.appendChild(tools)

    var tip = document.createElement('div')
    tip.id = 'miTip'
    tip.className = 'mi-tip'
    document.body.appendChild(tip)

    var prev = document.createElement('div')
    prev.id = 'miPreview'
    prev.className = 'mi-preview'
    document.body.appendChild(prev)

    var panel = document.createElement('div')
    panel.id = 'miPanel'
    panel.className = 'mi-panel'
    document.body.appendChild(panel)

    function mkInput(id, accept, capture, multiple) {
      var inp = document.createElement('input')
      inp.type = 'file'; inp.accept = accept; inp.multiple = !!multiple
      if (capture) inp.setAttribute('capture', capture)
      inp.style.display = 'none'; inp.id = id
      document.body.appendChild(inp)
      inp.onchange = function () {
        for (var i = 0; i < inp.files.length; i++) files.push(inp.files[i])
        renderPreview()
        inp.value = ''
        closeTools()
      }
      return inp
    }
    var camInput = mkInput('miCamInput', 'image/*', 'environment', false)
    var albumInput = mkInput('miAlbumInput', 'image/*', '', true)
    var docInput = mkInput('miDocInput', '.pdf,.txt,.doc,.docx', '', true)

    // 蓝珊精灵：点一下即可进入语音通话（相机功能仍在「更多」工具盘里）
    var buddy = document.getElementById('miBuddy')
    if (buddy) buddy.onclick = function () { openCall() }
    document.getElementById('miToolCam').onclick = function () { camInput.click() }
    document.getElementById('miToolAlbum').onclick = function () { albumInput.click() }
    document.getElementById('miToolFile').onclick = function () { docInput.click() }
    document.getElementById('miMore').onclick = function () {
      tools.className = tools.className.indexOf('on') >= 0 ? 'mi-tools' : 'mi-tools on'
    }
    function closeTools() { tools.className = 'mi-tools' }

    document.getElementById('miCall').onclick = function () { closeTools(); openCall() }
    document.getElementById('miToolCall').onclick = function () { closeTools(); openCall() }

    // 按住说话：豆包式「按下录音 / 抬手结束 / 上滑取消」，由共用语音模块处理
    var mic = document.getElementById('miMic')
    if (VOICE) {
      VOICE.bindHoldTalk(mic, {
        getBase: getBase,
        onText: function (text) {
          var inp = document.getElementById('miText')
          if (inp) inp.value = (inp.value ? inp.value.replace(/\s+$/, '') + ' ' : '') + text
          setStatus('已识别：' + text)
          setTimeout(function () { setStatus('') }, 2600)
        },
        onState: function (s) { setStatus(s === 'recording' ? '聆听中… 松开结束' : (s === 'cancel' ? '松开取消' : (s === 'asr' ? '识别中…' : ''))) },
        onError: function (m) { setStatus(m); setTimeout(function () { setStatus('') }, 3000) }
      })
    } else {
      // 兜底：共用模块未加载时保留旧式按住说话
      mic.addEventListener('pointerdown', function (e) { e.preventDefault(); startRec() })
      mic.addEventListener('pointerup', function (e) { e.preventDefault(); stopRec() })
      mic.addEventListener('pointerleave', function () { if (recording) stopRec() })
    }

    document.getElementById('miSend').onclick = send
    document.getElementById('miText').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') send()
    })

    updateVisibility()
  }

  function renderPreview() {
    var p = document.getElementById('miPreview')
    if (!p) return
    if (!files.length) { p.className = 'mi-preview'; return }
    p.className = 'mi-preview on'
    var html = '<div class="mi-files">'
    files.forEach(function (f, i) {
      if (f.type && f.type.indexOf('image/') === 0) {
        html += '<div class="mi-thumb"><img src="' + URL.createObjectURL(f) + '" />' +
                '<span class="mi-del" data-i="' + i + '" title="删除">×</span></div>'
      } else {
        html += '<div class="mi-thumb"><span class="mi-file">' + esc(f.name) + ' ' +
                (f.size / 1024).toFixed(0) + 'KB</span>' +
                '<span class="mi-del" data-i="' + i + '" title="删除">×</span></div>'
      }
    })
    html += '</div>'
    p.innerHTML = html
    Array.prototype.forEach.call(p.querySelectorAll('.mi-del'), function (btn) {
      btn.onclick = function () {
        files.splice(Number(btn.getAttribute('data-i')), 1)
        renderPreview()
      }
    })
  }

  function esc(s) {
    return String(s || '').replace(/[&<>"]/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]
    })
  }

  // 轻量 Markdown：标题/加粗/列表排版，DeepSeek 回答不再显示 ## ** 等原始标记
  function mdLite(s) {
    var t = esc(s)
    t = t.replace(/^#{1,4}\s*(.+)$/gm, '<b>$1</b>')
    t = t.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
    t = t.replace(/^\s*[-\u2022]\s+(.+)$/gm, '<span style="display:block;padding-left:14px;text-indent:-10px">\u2022 $1</span>')
    t = t.replace(/^\s*(\d+)[.\u3001]\s+(.+)$/gm, '<span style="display:block;padding-left:16px;text-indent:-14px">$1. $2</span>')
    t = t.replace(/\n/g, '<br/>')
    return t
  }

  var mediaRec = null, recChunks = [], recDone = null, recStream = null
  function toggleMic() {  // 兼容旧调用：点一下开始，再点一下结束
    if (recording) stopRec(); else startRec()
  }
  function startRec(doneCb) {
    var btn = document.getElementById('miMic')
    if (recording) return
    if (!navigator.mediaDevices || !window.MediaRecorder) { setStatus('当前浏览器不支持录音，请用文字输入'); return }
    recDone = typeof doneCb === 'function' ? doneCb : null
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      recStream = stream
      recChunks = []
      var mime = MediaRecorder.isTypeSupported('audio/webm') ? 'audio/webm' : ''
      mediaRec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined)
      mediaRec.ondataavailable = function (e) { if (e.data && e.data.size) recChunks.push(e.data) }
      mediaRec.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop() })
        recording = false
        if (btn) { btn.textContent = '🎤'; btn.className = 'mi-btn' }
        setStatus('识别中…')
        var blob = new Blob(recChunks, { type: mime || 'audio/webm' })
        var fd = new FormData()
        fd.append('file', blob, 'voice.webm')
        fd.append('lang', 'zh')
        fetch(API_BASE + '/agent/asr', { method: 'POST', body: fd })
          .then(function (r) { return r.json() })
          .then(function (j) {
            var text = j && j.text ? j.text.trim() : ''
            if (text) {
              if (recDone) { var cb = recDone; recDone = null; cb(text) }
              else {
                var inp = document.getElementById('miText')
                if (inp) inp.value = (inp.value ? inp.value + ' ' : '') + text
                setStatus('')
              }
            } else {
              if (recDone) { recDone = null; setStatus('') }
              setStatus('语音识别失败' + (j && j.error ? '：' + j.error : '（未听到内容）'))
            }
          })
          .catch(function (e) { recDone = null; setStatus('语音识别失败：' + e.message) })
      }
      mediaRec.start()
      recording = true
      if (btn) { btn.textContent = '⏹'; btn.className = 'mi-btn mi-rec' }
      setStatus(recDone ? '通话中… 说话吧' : '聆听中… 松开结束')
    }).catch(function () { setStatus('需要麦克风权限，请在浏览器设置中允许') })
  }
  function stopRec() {
    if (!recording) return
    try { mediaRec && mediaRec.state !== 'inactive' && mediaRec.stop() } catch (e) {}
  }

  // 打电话：豆包式全屏语音通话（大头像 + 音波 + 实时字幕 + 朗读 + 挂断）
  var calling = false
  function openCall() {
    if (calling) return
    if (!VOICE) { setStatus('语音模块未加载，请刷新页面重试'); return }
    calling = true
    var btn = document.getElementById('miCall')
    if (btn) btn.className = 'mi-btn mi-rec'
    setMood('happy', '📞 通话已接通')
    refreshBase()
    VOICE.openPhoneCall({
      avatar: './assets/mascot.png',
      name: '蓝珊精灵',
      getBase: getBase,
      getContext: function () { return window.__lastAnalysis || undefined },
      onClose: function () {
        calling = false
        if (btn) btn.className = 'mi-btn'
        setStatus(''); setMood('idle')
      }
    })
  }

  function setStatus(s) {
    var el = document.getElementById('miStatus')
    if (el) el.textContent = s
  }

  /* 精灵表情与动作：idle / think / happy / sad / wave / blink */
  var TIPS = [
    '🪸 白化到什么程度？我会按国标说清楚～',
    '🌊 想看热压力？给我经纬度就行！',
    '📷 上传一张水下照片，我来讲给你听～',
    '😊 科普、物种、修复建议都可以问我'
  ]
  var tipIdx = 0
  function setMood(mode, text) {
    var buddy = document.getElementById('miBuddy')
    var mood = document.getElementById('miMood')
    var tip = document.getElementById('miTip')
    if (buddy) {
      buddy.className = 'mi-buddy' + (mode && mode !== 'idle' ? ' mi-' + mode : '')
    }
    var emo = { idle: '😊', think: '🤔', happy: '🥰', sad: '😵', wave: '👋', blink: '😉' }
    if (mood) mood.textContent = emo[mode] || '😊'
    if (tip) {
      if (text) {
        tip.textContent = text
        tip.className = 'mi-tip on'
      } else {
        tip.className = 'mi-tip'
      }
    }
  }
  setInterval(function () {
    var bar = document.getElementById('miBar')
    var st = document.getElementById('miStatus')
    if (!bar || bar.style.display === 'none' || calling || !st || st.textContent) return
    setMood('blink', TIPS[tipIdx % TIPS.length])
    tipIdx++
    setTimeout(function () { setMood('idle') }, 4200)
  }, 11000)

  function fileToDataURL(f) {
    return new Promise(function (resolve) {
      var r = new FileReader()
      r.onload = function () { resolve(String(r.result)) }
      r.onerror = function () { resolve('') }
      r.readAsDataURL(f)
    })
  }

  function compressDataURL(dataUrl, maxDim, quality) {
    return new Promise(function (resolve) {
      var im = new Image()
      im.onload = function () {
        var s = Math.min(1, maxDim / Math.max(im.width, im.height))
        var cv = document.createElement('canvas')
        cv.width = Math.max(1, Math.round(im.width * s))
        cv.height = Math.max(1, Math.round(im.height * s))
        cv.getContext('2d').drawImage(im, 0, 0, cv.width, cv.height)
        resolve(cv.toDataURL('image/jpeg', quality))
      }
      im.onerror = function () { resolve(dataUrl) }
      im.src = dataUrl
    })
  }

  async function send() {
    var inp = document.getElementById('miText')
    var q = (inp.value || '').trim()
    if (!q && !files.length) { setStatus('请输入问题或选择文件'); return }
    if (!q) q = '请分析这个文件/图片'
    setStatus('分析中…')
    setMood('think', '🤔 让我查查知识库、联网资料和 NOAA 数据…')
    var panel = document.getElementById('miPanel')
    panel.className = 'mi-panel on'
    panel.innerHTML = '<h4>蓝珊 AI · 珊瑚科普问答 <span class="mi-close" id="miClose">✕</span></h4>' +
      '<div class="mi-msg">你：' + esc(q) + '</div>' +
      '<div class="mi-src-top" id="miSrcTop"></div>' +
      '<div class="mi-msg" id="miAns">分析中…</div>'
    document.getElementById('miClose').onclick = function () { panel.className = 'mi-panel' }

    try {
      // 图片压缩后发送；其他文件先只发文件名（服务端图片分析为主）
      var imgs = []
      var texts = []
      for (var i = 0; i < files.length; i++) {
        var f = files[i]
        if (f.type && f.type.indexOf('image/') === 0) {
          var du = await fileToDataURL(f)
          imgs.push(await compressDataURL(du, 1280, 0.8))
        } else {
          texts.push(f.name + ' (' + (f.size / 1024).toFixed(0) + 'KB)')
        }
      }
      if (texts.length) q += '\n[附件：' + texts.join('、') + ']'
      // 带上当前识别上下文 —— 与科普页智能问答同一数据源、同一口径
      var body = { question: q, context: (typeof window !== 'undefined' ? window.__lastAnalysis : null) || undefined }
      if (imgs.length) body.images = imgs
      // 思考中占位：先给反馈再等响应
      var ans0 = document.getElementById('miAns')
      if (ans0) ans0.innerHTML = '<span style="color:#6b8aa8">🤔 思考中，正在结合识别结果与数据库研判…</span>'
      var r = await fetch(API_BASE + '/agent/v2/chat', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
      })
      var j = await r.json()
      var ans = document.getElementById('miAns')
      if (ans) ans.innerHTML = j.answer ? mdLite(j.answer) : '未获得回答'
      // 来源置顶、可点击（有 url 的联网来源直接跳转；知识库/图鉴以标签呈现）
      var top = document.getElementById('miSrcTop')
      if (top && j.sources && j.sources.length) {
        var items = j.sources.slice(0, 9).map(function (s, i) {
          var title = (typeof s === 'string') ? s : (s.title || s.url || '')
          var url = (typeof s === 'string') ? '' : (s.url || '')
          var type = (typeof s === 'string') ? '来源' : (s.type || '来源')
          var label = '<span class="mi-src-i">' + (i + 1) + '</span>' + esc(title.slice(0, 24))
          return url
            ? '<a class="mi-src" href="' + esc(url) + '" target="_blank" rel="noopener">' + label + '<em>' + esc(type) + '</em></a>'
            : '<span class="mi-src">' + label + '<em>' + esc(type) + '</em></span>'
        }).join('')
        top.innerHTML = '<div class="mi-src-h">📎 参考来源 · ' + j.sources.length + ' 条</div><div class="mi-src-list">' + items + '</div>'
      }
      inp.value = ''
      files = []
      renderPreview()
      setStatus('')
      setMood('happy', '✨ 整理好啦！还想了解什么？')
      setTimeout(function () { setMood('idle') }, 4200)
    } catch (e) {
      var a = document.getElementById('miAns')
      if (a) a.textContent = '分析失败：' + e.message
      setStatus('')
      setMood('sad', '😵 网络好像开小差了，再试一次好不好？')
      setTimeout(function () { setMood('idle') }, 4200)
    }
  }

  function updateVisibility() {
    var bar = document.getElementById('miBar')
    var prev = document.getElementById('miPreview')
    var panel = document.getElementById('miPanel')
    var on = isOnAiPage()
    var tip = document.getElementById('miTip')
    if (bar) bar.style.display = on ? '' : 'none'
    if (tip && !on) tip.className = 'mi-tip'
    if (!on) {
      if (prev) prev.className = 'mi-preview'
      if (panel) panel.className = 'mi-panel'
    }
  }

  // 页面切换时更新显隐
  setInterval(updateVisibility, 1000)
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', build)
  else build()

  console.log('[蓝珊] 多元输入框已加载')
})()
