/**
 * 蓝珊 · 豆包式语音交互（共用模块）
 * 提供两个能力，供 multi-input.js 与 ai-chat.js 复用，保证两个对话框交互一致：
 *   1. bindHoldTalk(btn, opts)  —— 按住说话：按下开始录音、抬手/离开结束并识别；上滑取消
 *   2. openPhoneCall(opts)      —— 打电话：全屏通话界面（大头像 + 音波 + 实时字幕 + 朗读 + 挂断）
 * 底层统一走 /agent/asr（服务端 faster-whisper）+ /agent/v2/chat（DeepSeek）+ speechSynthesis。
 */
(function () {
  'use strict'
  if (window.__coralVoiceUI) return
  window.__coralVoiceUI = true

  var API_BASE = ''
  try {
    var cfg = require('../../utils/config.js')
    API_BASE = (cfg.CORAL_API || '').replace(/\/$/, '')
    if (cfg.CORAL_API_CANDIDATES && cfg.CORAL_API_CANDIDATES.length) {
      // 网页版同源优先；API_BASE 由调用方 resolveApiBase 覆盖更准
    }
  } catch (e) {}

  function setBase(b) { if (b) API_BASE = String(b).replace(/\/$/, '') }

  var CSS = `
.cv-mask{position:fixed;inset:0;z-index:9700;background:rgba(6,30,56,.55);backdrop-filter:blur(2px);display:flex;align-items:center;justify-content:center;opacity:0;transition:opacity .2s}
.cv-mask.on{opacity:1}
/* 按住说话浮层 */
.cv-hold{position:fixed;left:50%;bottom:150px;transform:translateX(-50%);z-index:9750;min-width:230px;max-width:88vw;
 background:rgba(14,32,54,.94);color:#eaf4ff;border-radius:18px;padding:16px 22px;text-align:center;
 box-shadow:0 12px 40px rgba(4,26,51,.45);display:none}
.cv-hold.on{display:block}
.cv-hold-txt{font-size:14px;font-weight:600;margin-bottom:10px}
.cv-hold-wave{display:flex;align-items:center;justify-content:center;gap:3px;height:26px}
.cv-hold-wave i{width:3px;height:6px;background:#5fc8ff;border-radius:3px;animation:cvWave .8s ease-in-out infinite}
.cv-hold-wave i:nth-child(2){animation-delay:.1s}.cv-hold-wave i:nth-child(3){animation-delay:.2s}
.cv-hold-wave i:nth-child(4){animation-delay:.3s}.cv-hold-wave i:nth-child(5){animation-delay:.4s}
.cv-hold-wave i:nth-child(6){animation-delay:.5s}.cv-hold-wave i:nth-child(7){animation-delay:.6s}
@keyframes cvWave{0%,100%{height:6px;opacity:.6}50%{height:24px;opacity:1}}
.cv-hold.cancel .cv-hold-txt{color:#ffb4b4}
.cv-hold.cancel .cv-hold-wave i{background:#ff8a8a}
/* 通话全屏 */
.cv-call{position:fixed;inset:0;z-index:9800;background:radial-gradient(circle at 50% 26%,#1b6ec9 0%,#0d3f86 42%,#062347 100%);
 color:#fff;display:flex;flex-direction:column;align-items:center;overflow:hidden}
.cv-call-hd{width:100%;padding:calc(env(safe-area-inset-top) + 14px) 16px 6px;display:flex;align-items:center;justify-content:space-between;gap:10px;box-sizing:border-box}
.cv-call-hd .t{font-size:13px;opacity:.9;display:flex;align-items:center;gap:6px;min-height:34px}
.cv-live-dot{display:none;width:8px;height:8px;border-radius:50%;background:#ff5252;box-shadow:0 0 0 3px rgba(255,82,82,.25);flex-shrink:0}
.cv-live-dot.on{display:inline-block}
.cv-call-hd .min{flex-shrink:0;font-size:26px;line-height:34px;text-align:center;background:rgba(255,255,255,.14);border:0;color:#fff;width:34px;height:34px;border-radius:50%;cursor:pointer;padding:0;font-family:Arial,"Helvetica Neue",sans-serif}
.cv-call-avatar{position:relative;margin-top:6vh;width:132px;height:132px;border-radius:50%;
 background:radial-gradient(circle at 50% 30%,#eaf7ff,#bcdcf8 70%);overflow:hidden;
 box-shadow:0 0 0 8px rgba(255,255,255,.10),0 0 0 18px rgba(255,255,255,.05),0 10px 30px rgba(0,0,0,.3)}
.cv-call-avatar img{width:100%;height:100%;object-fit:cover;object-position:50% 20%}
.cv-call-ring{position:absolute;inset:-2px;border-radius:50%;border:2px solid rgba(120,210,255,.7);animation:cvRing 1.8s ease-out infinite}
.cv-call-ring.r2{animation-delay:.9s}
@keyframes cvRing{0%{transform:scale(1);opacity:.7}100%{transform:scale(1.7);opacity:0}}
.cv-call-name{margin-top:16px;font-size:20px;font-weight:700;letter-spacing:1px}
.cv-call-state{margin-top:6px;font-size:13px;opacity:.85;height:18px}
.cv-call-cap{margin-top:8px;font-size:12px;opacity:.6}
.cv-call-subs{flex:1;width:100%;max-width:560px;overflow-y:auto;padding:18px 22px 8px;box-sizing:border-box;display:flex;flex-direction:column;gap:10px}
.cv-sub{max-width:86%;padding:9px 13px;border-radius:14px;font-size:13.5px;line-height:1.6;box-shadow:0 2px 8px rgba(0,0,0,.15)}
.cv-sub.me{align-self:flex-end;background:rgba(255,255,255,.92);color:#123}
.cv-sub.ai{align-self:flex-start;background:rgba(255,255,255,.16);color:#fff}
.cv-call-ctrl{width:100%;padding:10px 20px calc(env(safe-area-inset-bottom) + 26px);display:flex;align-items:center;justify-content:center;gap:34px;box-sizing:border-box}
.cv-talk{width:84px;height:84px;border-radius:50%;border:3px solid rgba(255,255,255,.85);background:rgba(255,255,255,.16);
 color:#fff;font-size:13px;font-weight:600;cursor:pointer;user-select:none;touch-action:none;
 display:flex;align-items:center;justify-content:center;flex-direction:column;box-shadow:0 8px 24px rgba(0,0,0,.25)}
.cv-talk .ic{font-size:28px;line-height:1}
.cv-talk.rec{background:#2f7fe0;transform:scale(1.06)}
.cv-hang{width:64px;height:64px;border-radius:50%;border:0;background:#e53935;color:#fff;font-size:28px;cursor:pointer;box-shadow:0 8px 24px rgba(229,57,53,.45)}
/* 音色切换按钮 + 弹出层 */
.cv-voice-btn{flex-shrink:0;display:flex;align-items:center;gap:4px;font-size:12px;line-height:1;background:rgba(255,255,255,.14);border:0;color:#fff;border-radius:999px;padding:8px 10px;cursor:pointer;max-width:150px}
.cv-voice-btn .cv-vn{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:104px}
.cv-voice-pop{position:fixed;z-index:9990;min-width:180px;background:#fff;color:#1a2b3c;border-radius:14px;padding:8px;box-shadow:0 10px 40px rgba(4,26,51,.35);animation:cvPop .16s ease-out}
@keyframes cvPop{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.cv-voice-title{font-size:12px;color:#7a8a9a;padding:6px 10px 8px;font-weight:600}
.cv-voice-item{display:flex;align-items:center;justify-content:space-between;width:100%;border:0;background:transparent;color:#1a2b3c;font-size:14px;padding:10px 12px;border-radius:10px;cursor:pointer;text-align:left}
.cv-voice-item:hover{background:#f0f6ff}
.cv-voice-item.on{background:#e7f1ff;color:#2E6EAE;font-weight:600}
.cv-voice-item b{color:#2E6EAE}
`
  var st = document.createElement('style')
  st.textContent = CSS
  document.head.appendChild(st)

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]
    })
  }

  /* ---------- 语音转写（服务端 whisper，国内可用） ---------- */
  function asr(blob) {
    var fd = new FormData()
    fd.append('file', blob, 'voice.webm')
    fd.append('lang', 'zh')
    return fetch(API_BASE + '/agent/asr', { method: 'POST', body: fd })
      .then(function (r) { return r.json() })
      .then(function (j) {
        var t = j && j.text ? String(j.text).trim() : ''
        if (!t) throw new Error((j && j.error) || '未听到内容')
        return t
      })
  }

  /* ---------- 录音器封装 ---------- */
  function Recorder() {
    this.rec = null; this.stream = null; this.chunks = []; this.mime = ''
  }
  Recorder.prototype.start = function () {
    var self = this
    if (!navigator.mediaDevices || !window.MediaRecorder) return Promise.reject(new Error('浏览器不支持录音'))
    return navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      self.stream = stream; self.chunks = []
      self.mime = MediaRecorder.isTypeSupported('audio/webm') ? 'audio/webm'
        : (MediaRecorder.isTypeSupported('audio/ogg') ? 'audio/ogg' : '')
      self.rec = new MediaRecorder(stream, self.mime ? { mimeType: self.mime } : undefined)
      self.rec.ondataavailable = function (e) { if (e.data && e.data.size) self.chunks.push(e.data) }
      return new Promise(function (resolve) {
        self.rec.onstart = resolve
        self.rec.start()
      })
    })
  }
  Recorder.prototype.stop = function () {
    var self = this
    return new Promise(function (resolve) {
      if (!self.rec || self.rec.state === 'inactive') { resolve(null); return }
      self.rec.onstop = function () {
        try { self.stream.getTracks().forEach(function (t) { t.stop() }) } catch (e) {}
        var blob = new Blob(self.chunks, { type: self.mime || 'audio/webm' })
        resolve(blob.size ? blob : null)
      }
      self.rec.stop()
    })
  }
  Recorder.prototype.isRecording = function () { return this.rec && this.rec.state === 'recording' }

  /* ---------- 音色（朗读声音）管理 ----------
   * 用户可自主选择男声/女声，持久化到 localStorage。
   * 音色列表来自服务端 /agent/voices（Edge TTS），失败用内置兜底列表。
   */
  var VOICE_KEY = 'coral_tts_voice'
  var DEFAULT_VOICES = [
    { id: 'female', name: '晓晓 · 女声', tag: '推荐' },
    { id: 'female2', name: '晓伊 · 女声' },
    { id: 'male', name: '云希 · 男声' },
    { id: 'male2', name: '云健 · 男声' },
    { id: 'male3', name: '云扬 · 男声' }
  ]
  function getVoice() {
    try { return localStorage.getItem(VOICE_KEY) || 'female' } catch (e) { return 'female' }
  }
  function setVoice(id) { try { localStorage.setItem(VOICE_KEY, id || 'female') } catch (e) {} }
  function voiceName(id) {
    var list = window.CoralVoiceVoices || DEFAULT_VOICES
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i].name
    return '晓晓 · 女声'
  }
  // 拉取服务端音色列表（供选择器渲染），结果缓存到 window.CoralVoiceVoices
  function loadVoices(cb) {
    fetch(API_BASE + '/agent/voices').then(function (r) { return r.json() })
      .then(function (j) {
        if (j && j.voices && j.voices.length) window.CoralVoiceVoices = j.voices
        if (cb) cb(window.CoralVoiceVoices || DEFAULT_VOICES)
      }).catch(function () { if (cb) cb(DEFAULT_VOICES) })
  }

  /* ---------- 朗读 ----------
   * 优先走服务端 Edge TTS（高质量、可选男女声），失败降级浏览器 speechSynthesis。
   * 保持签名 speak(text, onEnd) 不变；onEnd 在朗读结束或出错时回调一次。
   */
  var _ttsAudio = null  // 当前播放的 audio，切音色/停止时可中断
  function speak(text, onEnd) {
    var str = String(text || '').slice(0, 400)
    var done = false
    function finish() { if (done) return; done = true; if (onEnd) onEnd() }
    try { if (_ttsAudio) { _ttsAudio.pause(); _ttsAudio = null } } catch (e) {}
    try { window.speechSynthesis && window.speechSynthesis.cancel() } catch (e) {}

    var voice = getVoice()
    var usedServer = false
    try {
      fetch(API_BASE + '/agent/tts', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: str, voice: voice })
      }).then(function (r) {
        if (!r.ok) throw new Error('tts http ' + r.status)
        return r.blob()
      }).then(function (blob) {
        if (!blob || blob.size < 500) throw new Error('empty audio')
        usedServer = true
        var url = URL.createObjectURL(blob)
        var audio = new Audio(url)
        _ttsAudio = audio
        audio.onended = function () { URL.revokeObjectURL(url); finish() }
        audio.onerror = function () { URL.revokeObjectURL(url); fallback() }
        var p = audio.play()
        if (p && p.catch) p.catch(function () { fallback() })
        // 兜底超时：防止 onended 不触发
        setTimeout(function () { if (!done && !audio.paused && audio.ended) finish() },
                   Math.min(20000, 3000 + str.length * 320))
      }).catch(function () { fallback() })
    } catch (e) { fallback() }

    function fallback() {
      if (done || usedServer) return
      try {
        if (!window.speechSynthesis) { finish(); return }
        var u = new SpeechSynthesisUtterance(str)
        u.lang = 'zh-CN'; u.rate = 1.06
        // 男声用较低音调模拟
        u.pitch = (voice.indexOf('male') === 0) ? 0.75 : 1.05
        u.onend = finish; u.onerror = finish
        window.speechSynthesis.speak(u)
        setTimeout(function () {
          try { if (!window.speechSynthesis.speaking) finish() } catch (e) {}
        }, Math.min(12000, 2500 + str.length * 180))
      } catch (e) { finish() }
    }
  }
  function stopSpeak() {
    try { if (_ttsAudio) { _ttsAudio.pause(); _ttsAudio = null } } catch (e) {}
    try { window.speechSynthesis && window.speechSynthesis.cancel() } catch (e) {}
  }

  /* 弹出音色选择器：返回 Promise，选中后 resolve(voiceId) */
  function pickVoice(anchorEl, cb) {
    loadVoices(function (list) {
      try { document.querySelectorAll('.cv-voice-pop').forEach(function (n) { n.remove() }) } catch (e) {}
      var pop = document.createElement('div')
      pop.className = 'cv-voice-pop'
      var html = '<div class="cv-voice-title">选择声音</div>'
      list.forEach(function (v) {
        var on = v.id === getVoice()
        html += '<button class="cv-voice-item' + (on ? ' on' : '') + '" data-v="' + v.id + '">' +
          '<span>' + esc(v.name) + '</span>' + (on ? '<b>✓</b>' : '') + '</button>'
      })
      pop.innerHTML = html
      document.body.appendChild(pop)
      // 定位到按钮上方
      try {
        var r = anchorEl.getBoundingClientRect()
        var pw = pop.offsetWidth || 190
        pop.style.left = Math.max(8, Math.min(window.innerWidth - pw - 8, r.left)) + 'px'
        pop.style.top = Math.max(8, r.top - pop.offsetHeight - 10) + 'px'
      } catch (e) {}
      pop.querySelectorAll('.cv-voice-item').forEach(function (btn) {
        btn.onclick = function (ev) {
          ev.stopPropagation()
          var id = btn.getAttribute('data-v')
          setVoice(id)
          pop.remove()
          if (cb) cb(id)
        }
      })
      setTimeout(function () {
        var close = function (e) { if (!pop.contains(e.target)) { pop.remove(); document.removeEventListener('click', close) } }
        document.addEventListener('click', close)
      }, 0)
    })
  }

  /* ---------- 按住说话 ----------
   * opts: { onText(text), getBase(), onState(text) }
   * 按下开始、抬手/离开结束；上滑取消。
   */
  function bindHoldTalk(btn, opts) {
    opts = opts || {}
    if (!btn || btn.__cvBound) return
    btn.__cvBound = true
    btn.style.touchAction = 'none'
    var rec = new Recorder()
    var holding = false, cancelled = false, startY = 0
    var layer = document.getElementById('cvHoldLayer')
    if (!layer) {
      layer = document.createElement('div')
      layer.id = 'cvHoldLayer'
      layer.className = 'cv-hold'
      layer.innerHTML = '<div class="cv-hold-txt">🎤 松开发送 · 上滑取消</div>' +
        '<div class="cv-hold-wave"><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div>'
      document.body.appendChild(layer)
    }
    function showLayer(on, cancel) {
      layer.className = 'cv-hold' + (on ? ' on' : '') + (cancel ? ' cancel' : '')
      layer.querySelector('.cv-hold-txt').textContent = cancel ? '↑ 松开取消' : '🎤 松开发送 · 上滑取消'
    }
    function state(s) { if (opts.onState) opts.onState(s) ; if (btn.setAttribute) btn.setAttribute('data-state', s || '') }

    function begin(e) {
      e.preventDefault()
      if (holding) return
      var base = opts.getBase && opts.getBase()
      if (base) setBase(base)
      holding = true; cancelled = false
      startY = (e.clientY != null) ? e.clientY : 0
      showLayer(true, false)
      if (btn.classList) btn.classList.add('rec')
      state('recording')
      rec.start().catch(function (err) {
        holding = false; showLayer(false); if (btn.classList) btn.classList.remove('rec')
        state(''); if (opts.onError) opts.onError(err.message || '无法访问麦克风')
      })
    }
    function move(e) {
      if (!holding) return
      var y = (e.clientY != null) ? e.clientY : startY
      if (startY - y > 60) { // 上滑取消
        if (!cancelled) { cancelled = true; showLayer(true, true); state('cancel') }
      } else if (cancelled) {
        cancelled = false; showLayer(true, false); state('recording')
      }
    }
    function end(e) {
      if (!holding) return
      e && e.preventDefault && e.preventDefault()
      holding = false
      showLayer(false)
      if (btn.classList) btn.classList.remove('rec')
      state('')
      rec.stop().then(function (blob) {
        if (cancelled || !blob) return
        state('asr')
        if (opts.onState) opts.onState('识别中…')
        asr(blob).then(function (text) {
          if (opts.onText) opts.onText(text)
        }).catch(function (err) {
          if (opts.onError) opts.onError(err.message || '语音识别失败')
        }).then(function () { state('') })
      })
    }
    btn.addEventListener('pointerdown', begin)
    btn.addEventListener('pointermove', move)
    btn.addEventListener('pointerup', end)
    btn.addEventListener('pointercancel', function () { cancelled = true; end() })
    // 鼠标离开按钮也结束（触屏 pointerup 已覆盖）
    btn.addEventListener('pointerleave', function (e) { if (holding && e.pointerType === 'mouse') end(e) })
    // 键盘可访问
    btn.addEventListener('keydown', function (e) { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); if (!holding) begin(e) } })
    btn.addEventListener('keyup', function (e) { if (e.key === ' ' || e.key === 'Enter') end(e) })
  }

  /* ---------- 打电话（豆包式全屏通话） ----------
   * opts: { avatar, name, getContext(), getBase(), onClose() }
   */
  function openPhoneCall(opts) {
    opts = opts || {}
    var base = opts.getBase && opts.getBase()
    if (base) setBase(base)
    var active = true
    var rec = new Recorder()
    var mask = document.createElement('div')
    mask.className = 'cv-mask on'
    mask.innerHTML =
        '<div class="cv-call">' +
        '<div class="cv-call-hd"><div class="t"><span class="cv-live-dot" id="cvLive"></span>蓝珊精灵 · 语音通话</div>' +
          '<button class="cv-voice-btn" id="cvVoice" title="切换声音">🔊 <span class="cv-vn">' + esc(voiceName(getVoice())) + '</span> ▾</button>' +
          '<button class="min" id="cvMin" title="最小化">×</button></div>' +
        '<div class="cv-call-avatar"><img src="' + esc(opts.avatar || './assets/mascot.png') + '" alt="蓝珊精灵"/>' +
          '<span class="cv-call-ring"></span><span class="cv-call-ring r2"></span></div>' +
        '<div class="cv-call-name">' + esc(opts.name || '蓝珊精灵') + '</div>' +
        '<div class="cv-call-state" id="cvState">正在接听…</div>' +
        '<div class="cv-call-cap">按住下方按钮说话，松开后我会回答</div>' +
        '<div class="cv-call-subs" id="cvSubs"></div>' +
        '<div class="cv-call-ctrl">' +
          '<button class="cv-talk" id="cvTalk"><span class="ic">🎤</span><span>按住说话</span></button>' +
          '<button class="cv-hang" id="cvHang" title="挂断">📴</button>' +
        '</div>' +
      '</div>'
    document.body.appendChild(mask)
    var $ = function (id) { return mask.querySelector('#' + id) }
    var stateEl = $('cvState'), subs = $('cvSubs'), talk = $('cvTalk')
    function state(s) { if (stateEl) stateEl.textContent = s || '' }
    function push(role, text) {
      if (!subs) return
      var d = document.createElement('div')
      d.className = 'cv-sub ' + (role === 'me' ? 'me' : 'ai')
      d.textContent = text
      subs.appendChild(d); subs.scrollTop = subs.scrollHeight
    }

    // 接通提示
    speak('你好，我是蓝珊精灵，珊瑚保育助手。请按住说话，问我珊瑚的问题吧。', function () {
      if (active) state('请按住「按住说话」')
    })
    state('已接通 · 请按住说话')
    $('cvLive').className = 'cv-live-dot on'

    var holding = false, cancelled = false, startY = 0, busy = false
    function begin(e) {
      e.preventDefault()
      if (holding || busy) return
      holding = true; cancelled = false
      startY = (e.clientY != null) ? e.clientY : 0
      stopSpeak()
      talk.classList.add('rec')
      state('正在聆听…')
      rec.start().catch(function () { holding = false; talk.classList.remove('rec'); state('麦克风不可用') })
    }
    function move(e) {
      if (!holding) return
      var y = (e.clientY != null) ? e.clientY : startY
      cancelled = (startY - y > 60)
      state(cancelled ? '松开取消' : '正在聆听…')
    }
    function end(e) {
      if (!holding) return
      e && e.preventDefault && e.preventDefault()
      holding = false
      talk.classList.remove('rec')
      rec.stop().then(function (blob) {
        if (!active) return
        if (cancelled || !blob) { state('已取消 · 请按住说话'); return }
        state('识别中…')
        return asr(blob).then(function (text) {
          if (!active) return
          push('me', text)
          state('🤔 思考中…')
          busy = true
          var ctx = opts.getContext && opts.getContext()
          return fetch(API_BASE + '/agent/v2/chat', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question: text, context: ctx || undefined })
          }).then(function (r) { return r.json() }).then(function (j) {
            if (!active) return
            var ans = j && j.answer ? j.answer : '抱歉，我暂时没听清楚，请再说一次。'
            push('ai', ans)
            state('正在回答…')
            speak(ans, function () {
              busy = false
              if (active) state('请按住「按住说话」继续')
            })
          })
        })
      }).catch(function (err) {
        busy = false
        if (active) state('出错了：' + (err && err.message ? err.message : '请重试'))
      })
    }
    talk.addEventListener('pointerdown', begin)
    talk.addEventListener('pointermove', move)
    talk.addEventListener('pointerup', end)
    talk.addEventListener('pointercancel', function () { cancelled = true; end() })
    talk.addEventListener('pointerleave', function (e) { if (holding && e.pointerType === 'mouse') end(e) })

    function hang() {
      active = false
      stopSpeak()
      try { if (rec.isRecording()) rec.rec.stop() } catch (e) {}
      if (opts.onClose) opts.onClose()
      mask.remove()
    }
    $('cvHang').onclick = hang
    var voiceBtn = $('cvVoice')
    if (voiceBtn) voiceBtn.onclick = function (ev) {
      ev.stopPropagation()
      pickVoice(voiceBtn, function (id) {
        var vn = voiceBtn.querySelector('.cv-vn')
        if (vn) vn.textContent = voiceName(id)
        // 切音色后试听一句
        if (active) speak('你好，这是新的声音。', function () { if (active && !busy) state('请按住「按住说话」继续') })
      })
    }
    $('cvMin').onclick = function () {
      // 最小化：缩成小悬浮球，点击可展开（这里简单处理为收起面板但保留后台朗读）
      mask.style.display = 'none'
      var pill = document.createElement('div')
      pill.textContent = '📞 通话中'
      pill.style.cssText = 'position:fixed;right:16px;bottom:96px;z-index:9790;background:#2E6EAE;color:#fff;border-radius:999px;padding:8px 14px;font-size:12px;cursor:pointer;box-shadow:0 4px 14px rgba(13,71,161,.4)'
      pill.onclick = function () { mask.style.display = ''; pill.remove() }
      document.body.appendChild(pill)
    }
    return { close: hang }
  }

  window.CoralVoice = {
    setBase: setBase,
    bindHoldTalk: bindHoldTalk,
    openPhoneCall: openPhoneCall,
    speak: speak,
    stopSpeak: stopSpeak,
    getVoice: getVoice,
    setVoice: setVoice,
    loadVoices: loadVoices,
    pickVoice: pickVoice,
    voiceName: voiceName
  }
  console.log('[蓝珊] 豆包式语音交互模块已加载')
})()
