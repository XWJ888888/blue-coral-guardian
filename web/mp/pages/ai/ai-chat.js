/**
 * AI 对话浮层：入口放在「珊瑚科普」页，支持文字/图文混问、多轮上下文
 * 复用 /agent/v2/chat（意图识别 + 工具调度 + 记忆）
 */
// 蓝珊 AI 对话浮层：纯浏览器 DOM + fetch，不依赖小程序 require 环境

let _injected = false
let _sessionId = ''
let _history = []
let _onscience = (location.hash || '').indexOf('#/knowledge') === 0  // AI 问答入口所在页

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
}

/* 轻量 Markdown 渲染：标题/加粗/列表/行内代码 → 排版好的 HTML（先转义再替换，防注入）。
   DeepSeek 回答常带 ##、**、- 等标记，直接 textContent 会显得像乱码。 */
function mdLite(s) {
  let t = esc(s)
  t = t.replace(/^#{1,4}\s*(.+)$/gm, '<b>$1</b>')
  t = t.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
  t = t.replace(/`([^`\n]+)`/g, '<code>$1</code>')
  t = t.replace(/^\s*[-•]\s+(.+)$/gm, '<span style="display:block;padding-left:14px;text-indent:-10px">• $1</span>')
  t = t.replace(/^\s*(\d+)[.、]\s+(.+)$/gm, '<span style="display:block;padding-left:16px;text-indent:-14px">$1. $2</span>')
  t = t.replace(/\n/g, '<br/>')
  return t
}

function panelHtml() {
  const msgs = _history.map(msgHtml).join('')
  return `
  <div class="cm-head"><div><div class="cm-title">玄玑 · 珊瑚礁保育大模型</div>
    <div class="cm-sub">蓝珊智护 AI 助手 · 语音 / 图文混问 · 42 年 NOAA 档案 + 图鉴 + 国标 · 回答可溯源</div></div>
    <button class="cm-close" onclick="window.__chatClose()">✕</button></div>
  <div class="cm-msgs" id="cmMsgs">${msgs || '<div class="cm-hint">问问我：这是什么珊瑚？这片礁区热压力如何？或点 🎤 说话、上传水下照片与文件。<br>我会结合你当前的识别结果与定位坐标，实时调取 NOAA 数据作答。</div>'}</div>
  <div class="cm-quick">
    <button onclick="window.__chatAsk('这片礁区现在热压力如何？')">热压力</button>
    <button onclick="window.__chatAsk('结合NOAA数据，现在适合投放珊瑚苗吗？')">投放建议</button>
    <button onclick="window.__chatAsk('这是什么珊瑚？')">识别物种</button>
    <button onclick="window.__chatAsk('如何评估珊瑚白化等级？')">白化科普</button>
  </div>
  <div class="cm-input">
    <button class="cm-pick" onclick="window.__chatPickImg()" title="上传水下照片">🖼</button>
    <button class="cm-pick cm-pick-file" onclick="window.__chatPickFile()" title="上传文件（PDF / Word / TXT）">📎</button>
    <button class="cm-mic" id="cmMic" title="按住说话（松开发送，上滑取消）">🎤</button>
    <input id="cmText" placeholder="输入问题、说话，或上传水下照片 / 文件…" />
    <button class="cm-mic" id="cmCall" style="background:#e3f2fd;color:#1565c0" title="打电话">📞</button>
    <button class="cm-send" onclick="window.__chatSend()">发送</button>
  </div>
  <div id="cmImgs" class="cm-imgs"></div>
  <div id="cmFiles" class="cm-imgs cm-files"></div>`
}

const STYLE = `
.cm-fab{position:fixed;right:16px;bottom:96px;width:58px;height:58px;border-radius:50%;padding:0;
 background:radial-gradient(circle at 50% 30%,#eaf6ff,#cfe8fb 70%);color:#fff;border:0;overflow:hidden;
 box-shadow:0 5px 18px rgba(61,135,214,.42),inset 0 0 0 3px rgba(255,255,255,.85);cursor:pointer;z-index:9000;
 animation:cmBob 3.6s ease-in-out infinite}
.cm-fab img{width:100%;height:100%;object-fit:cover;object-position:50% 22%;display:block}
@keyframes cmBob{0%,100%{transform:translateY(0)}50%{transform:translateY(-7px)}}
.cm-fab-name{position:fixed;right:16px;bottom:82px;z-index:9000;text-align:center;
 font-size:10px;font-weight:700;color:#fff;background:rgba(61,135,214,.9);
 border-radius:999px;padding:1px 8px;width:58px;box-sizing:border-box}
.cm-fab-bubble{position:fixed;right:84px;bottom:108px;z-index:9000;max-width:190px;
 background:#fff;color:#24384f;border:1px solid #dce6f2;border-radius:13px 13px 3px 13px;
 padding:7px 11px;font-size:11.5px;line-height:1.6;cursor:pointer;
 box-shadow:0 4px 14px rgba(61,135,214,.18);transition:opacity .3s}
.cm-fab-bubble::after{content:'';position:absolute;right:-6px;bottom:11px;
 border:6px solid transparent;border-left-color:#fff}
.cm-panel{position:fixed;left:0;right:0;bottom:0;top:44px;background:#f5f9ff;z-index:9500;
 display:flex;flex-direction:column;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}
.cm-head{display:flex;justify-content:space-between;align-items:center;padding:14px 16px;
 background:linear-gradient(135deg,#2E6EAE,#3D87D6);color:#fff;flex:none}
.cm-title{font-size:16px;font-weight:700}.cm-sub{font-size:10.5px;opacity:.85;margin-top:2px}
.cm-close{background:rgba(255,255,255,.18);border:0;color:#fff;width:30px;height:30px;border-radius:50%;font-size:16px;cursor:pointer}
.cm-msgs{flex:1;overflow-y:auto;padding:14px 14px 4px}
.cm-msg{margin-bottom:12px}.cm-msg.mine{text-align:right}
.cm-who{font-size:10px;color:#8a99a8;margin-bottom:3px}
.cm-bubble{display:inline-block;max-width:88%;padding:10px 12px;border-radius:12px;font-size:13px;
 line-height:1.65;background:#fff;color:#24384f;box-shadow:0 1px 4px rgba(16,35,31,.07);text-align:left;white-space:pre-wrap}
.cm-msg.mine .cm-bubble{background:#3D87D6;color:#fff}
.cm-hint{font-size:12px;color:#8a99a8;text-align:center;margin-top:40px;line-height:1.8}
.cm-quick{display:flex;gap:6px;padding:0 12px 8px;overflow-x:auto;flex:none}
.cm-quick button{flex:none;font-size:11px;padding:6px 10px;border:1px solid #bbdefb;border-radius:14px;
 background:#e3f2fd;color:#1565c0;cursor:pointer}
.cm-input{display:flex;gap:6px;padding:8px 12px 12px;background:#fff;border-top:1px solid #e8eef5;flex:none}
.cm-input input{flex:1;border:1px solid #dce6f2;border-radius:18px;padding:9px 12px;font-size:13px;outline:none}
.cm-pick,.cm-send,.cm-mic{border:0;border-radius:18px;padding:0 12px;font-size:14px;cursor:pointer;flex:none}
.cm-pick{background:#e3f2fd;color:#1565c0}.cm-pick-file{background:#f3e5f5;color:#7b1fa2}
.cm-send{background:#3D87D6;color:#fff;font-size:12px;font-weight:600}
.cm-files .cm-filechip{display:inline-flex;align-items:center;gap:5px;background:#f3e5f5;color:#6a1b9a;border:1px solid #e1bee7;border-radius:14px;padding:5px 9px;font-size:12px;max-width:80vw}
.cm-files .cm-filechip .cm-fname{max-width:56vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cm-files .cm-filechip .cm-fdel{cursor:pointer;font-weight:700;color:#9c27b0}
.cm-mic{background:#e8f5e9;color:#2e7d32}
.cm-mic.recording{background:#e53935;color:#fff;animation:cmPulse 1s ease-in-out infinite}
@keyframes cmPulse{0%,100%{transform:scale(1);box-shadow:0 0 0 0 rgba(229,57,53,.5)}50%{transform:scale(1.12);box-shadow:0 0 0 7px rgba(229,57,53,0)}}
.cm-imgs{display:flex;gap:8px;padding:0 12px 8px;background:#fff;flex:none;flex-wrap:wrap}
.cm-imgs .cm-thumb{position:relative}
.cm-imgs img{width:44px;height:44px;object-fit:cover;border-radius:8px;border:1px solid #dce6f2}
.cm-imgs .cm-del{position:absolute;right:-4px;top:-4px;width:16px;height:16px;line-height:14px;text-align:center;
 border-radius:50%;background:#e53935;color:#fff;font-size:11px;cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.25)}
.cm-bubble-img{margin-bottom:6px;text-align:right}
.cm-msg.bot .cm-bubble-img{text-align:left}
.cm-bubble-img img{max-width:180px;max-height:130px;object-fit:cover;border-radius:10px;
 border:1px solid #dce6f2;cursor:zoom-in;box-shadow:0 1px 6px rgba(16,35,31,.12)}
.cm-sources{margin-bottom:8px;padding:8px 10px;background:linear-gradient(180deg,#eef5ff,#f8fbff);
 border:1px solid #d5e6fa;border-radius:10px;text-align:left}
.cm-src-title{font-size:11px;color:#2b6cb0;margin-bottom:5px;font-weight:700}
.cm-src{display:flex;align-items:center;gap:6px;font-size:11.5px;color:#1565c0;text-decoration:none;line-height:1.8;
 padding:2px 0}
a.cm-src:hover{text-decoration:underline}
.cm-src-i{flex:none;width:16px;height:16px;line-height:16px;text-align:center;border-radius:50%;
 background:#3D87D6;color:#fff;font-size:10px}
.cm-src em{margin-left:auto;font-style:normal;font-size:9px;color:#6a86a3;background:#e8f1fb;border-radius:5px;padding:1px 5px}
.cm-zoom{position:fixed;inset:0;background:rgba(0,0,0,.72);z-index:9600;display:flex;
 align-items:center;justify-content:center;cursor:zoom-out}
.cm-zoom img{max-width:92vw;max-height:88vh;border-radius:12px;box-shadow:0 8px 40px rgba(0,0,0,.5)}
`

let _pendingImages = []
let _pendingFiles = []   // 文档附件（PDF/TXT/DOC…），文本类读取内容随问题发送

/* ---- 发送前压缩：长边≤1280、JPEG q0.82，返回 dataURL（失败回退原 file 转 dataURL） ---- */
async function compressToDataURL(src, maxDim = 1280, quality = 0.82) {
  const asURL = (s) => (typeof s === 'string') ? s : URL.createObjectURL(s)
  const url = asURL(src)
  try {
    const img = await new Promise((res, rej) => {
      const im = new Image()
      im.onload = () => res(im); im.onerror = rej; im.src = url
    })
    const longEdge = Math.max(img.naturalWidth, img.naturalHeight)
    const scale = Math.min(1, maxDim / longEdge)
    const cv = document.createElement('canvas')
    cv.width = Math.max(1, Math.round(img.naturalWidth * scale))
    cv.height = Math.max(1, Math.round(img.naturalHeight * scale))
    cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height)
    const data = cv.toDataURL('image/jpeg', quality)
    return data
  } catch (e) {
    // 回退：直接 FileReader 转 dataURL
    if (typeof src === 'string') return src
    return await new Promise((resolve) => {
      const fr = new FileReader()
      fr.onload = () => resolve(String(fr.result))
      fr.readAsDataURL(src)
    })
  } finally {
    if (typeof src !== 'string') URL.revokeObjectURL(url)
  }
}

function mount() {
  if (_injected || document.getElementById('cmFab')) return
  const st = document.createElement('style')
  st.textContent = STYLE
  document.head.appendChild(st)

  // 蓝珊精灵形象（悬浮小人物 + 昵称 + 轮播气泡）
  const name = document.createElement('div')
  name.id = 'cmFabName'
  name.className = 'cm-fab-name'
  name.textContent = '蓝珊精灵'
  document.body.appendChild(name)

  const tip = document.createElement('div')
  tip.id = 'cmFabTip'
  tip.className = 'cm-fab-bubble'
  tip.onclick = () => { if (window.__chatOpen) window.__chatOpen() }
  document.body.appendChild(tip)
  const TIPS = [
    '我是蓝珊精灵，点我问珊瑚知识 🪸',
    '试试问我：珊瑚白化能恢复吗？',
    '拍照离珊瑚 1 米，识别更准哦 📷',
    '今天海况如何？先看看热压力 🌊',
  ]
  let ti = 0
  const setTip = () => { tip.textContent = TIPS[ti % TIPS.length] }
  setTip()
  setInterval(() => {
    ti += 1
    tip.style.opacity = 0
    setTimeout(() => { setTip(); tip.style.opacity = 1 }, 320)
  }, 7000)

  const fab = document.createElement('button')
  fab.id = 'cmFab'
  fab.className = 'cm-fab'
  fab.title = 'AI 问答'
  fab.innerHTML = '<img src="./assets/mascot.png" alt="蓝珊精灵"/>'
  fab.style.display = _onscience ? '' : 'none'
  fab.onclick = () => {
    if (document.getElementById('cmPanel')) window.__chatClose()
    else if (window.__chatOpen) window.__chatOpen()
  }
  document.body.appendChild(fab)
  _injected = true
}

;[80, 400, 1000].forEach((t) => setTimeout(mount, t))

/* 入口约束：AI 智能问答只在「珊瑚科普」页开放。
   运行时每次绘页都会发 mp:painted（detail.__name 即页面名），据此显示/隐藏浮球；
   离开科普页时顺手收起面板，避免跨页残留。 */
function syncPage(name) {
  _onscience = name === 'knowledge'
  const fab = document.getElementById('cmFab')
  if (fab) fab.style.display = _onscience ? '' : 'none'
  const nm = document.getElementById('cmFabName')
  if (nm) nm.style.display = _onscience ? '' : 'none'
  const tp = document.getElementById('cmFabTip')
  if (tp) tp.style.display = _onscience ? '' : 'none'
  if (!_onscience && document.getElementById('cmPanel')) window.__chatClose()
}
window.addEventListener('mp:painted', function (e) {
  const inst = e && e.detail
  if (inst && inst.__name) syncPage(inst.__name)
})
window.addEventListener('hashchange', function () {
  // 深链直接落到科普页时，mp.js 可能先于浮球挂载绘页 → 补一次挂载/同步
  setTimeout(function () {
    if (!document.getElementById('cmFab')) mount()
    const m = (location.hash || '').match(/^#\/([^?/]+)/)
    if (m) syncPage(m[1])
  }, 120)
})

/* 供科普页入口卡调用的打开方法 */
window.__chatOpen = function () {
  if (!_injected) mount()
  if (document.getElementById('cmPanel')) return
  const panel = document.createElement('div')
  panel.id = 'cmPanel'
  panel.className = 'cm-panel'
  panel.innerHTML = panelHtml()
  document.body.appendChild(panel)
  const msgs = document.getElementById('cmMsgs')
  if (msgs) msgs.scrollTop = msgs.scrollHeight
  bindPanelVoice()
}

/* 面板内 voiced 绑定：按住说话 + 打电话，统一走共用语音模块（与识别页一致） */
function bindPanelVoice() {
  const V = window.CoralVoice
  const mic = document.getElementById('cmMic')
  const call = document.getElementById('cmCall')
  if (V && mic && !mic.__cvBound) {
    V.bindHoldTalk(mic, {
      onText: function (text) {
        const inp = document.getElementById('cmText')
        if (inp) inp.value = (inp.value ? inp.value.replace(/\s+$/, '') + ' ' : '') + text
        send('')
      },
      onState: function (s) {
        if (s === 'asr' || s === 'recording' || s === 'cancel') {
          const inp = document.getElementById('cmText')
          if (inp) inp.placeholder = s === 'recording' ? '🎤 松开发送 · 上滑取消' : (s === 'cancel' ? '↑ 松开取消' : '识别中…')
        } else {
          const inp = document.getElementById('cmText')
          if (inp) inp.placeholder = '输入问题、按住说话，或上传水下照片…'
        }
      },
      onError: function (m) {
        _history.push({ role: 'assistant', content: '语音识别失败：' + m })
        render()
      }
    })
  }
  if (call && !call.__cvBound) {
    call.__cvBound = true
    call.onclick = function () {
      if (!V) return
      const la = (typeof window !== 'undefined') ? window.__lastAnalysis : null
      V.openPhoneCall({
        avatar: './assets/mascot.png', name: '蓝珊精灵',
        getContext: function () { return la },
        onClose: function () {}
      })
    }
  }
}

async function send(question) {
  const input = document.getElementById('cmText')
  let text = question || (input && input.value.trim()) || ''
  if (!text && !_pendingImages.length && !_pendingFiles.length) return
  if (input) input.value = ''
  // 文档附件：文本类读出内容随问题发送，其余以文件名作为上下文
  if (_pendingFiles.length) {
    const parts = await Promise.all(_pendingFiles.map(fileToContext))
    const extra = parts.join('\n\n')
    text = text ? (extra + '\n\n' + text) : extra
  }
  // 识别页引用：问题里提到"这张照片/这个"时，自动把识别页那张图一并发出
  let refImage = null
  if (!_pendingImages.length && text &&
      /这张|这个|这照片|刚拍的|刚才那张|我发的|这张图/.test(text)) {
    const la = (typeof window !== 'undefined') ? window.__lastAnalysis : null
    if (la && la.imgUrl) {
      try {
        const r = await fetch(la.imgUrl)
        const blob = await r.blob()
        refImage = await compressToDataURL(blob)
      } catch (e) { /* 引用图取不到就只发文字 */ }
    }
  }
  // 用户消息：文字 + 图片缩略图一并入列（气泡里能看到发出去的图）
  const imgs = _pendingImages.slice()
  if (refImage && !imgs.length) imgs.push(null)   // 占位：refImage 走 dataURL
  const userMsg = { role: 'user', content: text || (imgs.length ? '[图片]' : '') }
  _history.push(userMsg)
  if (imgs.length) {
    if (refImage) { userMsg.image = refImage; render() }
    else {
      compressToDataURL(imgs[0]).then((d) => { userMsg.image = d; render() })
    }
  }
  render()
  // 思考中占位：立刻给用户反馈，响应回来后原位替换
  _history.push({ role: 'assistant', content: '🤔 思考中，正在检索图鉴数据库与联网资料…', pending: true })
  render()
  try {
    const b64s = await Promise.all(imgs.map((p) => (refImage && !p) ? Promise.resolve(refImage) : compressToDataURL(p)))
    _pendingImages = []
    _pendingFiles = []
    const imgsBox = document.getElementById('cmImgs')
    if (imgsBox) imgsBox.innerHTML = ''
    const filesBox = document.getElementById('cmFiles')
    if (filesBox) filesBox.innerHTML = ''
    // 带上完整识别结果作为上下文：与科普问答 / 识别结论同一套统一口径
    const la = (typeof window !== 'undefined') ? window.__lastAnalysis : null
    const body = {
      question: text, sessionId: _sessionId, images: b64s,
      lat: la && la.lat, lon: la && la.lon, year: la && la.year,
      context: la || null
    }
    const res = await fetch('/agent/v2/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    })
    const d = await res.json()
    if (!res.ok) throw new Error(d.detail || '服务异常')
    _sessionId = d.sessionId || _sessionId
    _history[_history.length - 1] = { role: 'assistant', content: d.answer || '（无回答）',
                     sources: Array.isArray(d.sources) ? d.sources : [] }
    render()
  } catch (e) {
    _history[_history.length - 1] = { role: 'assistant', content: '请求失败：' + (e.message || e) }
    render()
  }
}

function msgHtml(m) {
  const who = m.role === 'user' ? '我' : '蓝珊 AI'
  const cls = m.role === 'user' ? 'mine' : 'bot'
  const img = m.image ? `<div class="cm-bubble-img"><img src="${m.image}" onclick="window.__chatZoom(this.src)"/></div>` : ''
  // 来源置顶、可点击；联网来源跳转原文，知识库/图鉴来源以类型标签呈现
  const sources = (m.sources && m.sources.length)
    ? `<div class="cm-sources"><div class="cm-src-title">📎 参考来源 · ${m.sources.length} 条（可点击）</div>${m.sources.slice(0, 9).map((s, i) => {
        const title = (typeof s === 'string') ? s : (s.title || s.url || '')
        const url = (typeof s === 'string') ? '' : (s.url || '')
        const type = (typeof s === 'string') ? '来源' : (s.type || '来源')
        const inner = `<span class="cm-src-i">${i + 1}</span><span>${esc(title.slice(0, 40))}</span><em>${esc(type)}</em>`
        return url ? `<a class="cm-src" href="${esc(url)}" target="_blank" rel="noopener">${inner}</a>`
                   : `<span class="cm-src">${inner}</span>`
      }).join('')}</div>`
    : ''
  return `<div class="cm-msg ${cls}"><div class="cm-who">${who}</div>${img}${sources}<div class="cm-bubble">${m.role === 'user' ? esc(m.content) : mdLite(m.content)}</div></div>`
}

function render() {
  const box = document.getElementById('cmMsgs')
  if (!box) return
  box.innerHTML = _history.map(msgHtml).join('')
  box.scrollTop = box.scrollHeight
}

/* 点击气泡图放大查看 */
window.__chatZoom = function (src) {
  const ov = document.createElement('div')
  ov.className = 'cm-zoom'
  ov.innerHTML = `<img src="${src}"/>`
  ov.onclick = () => ov.remove()
  document.body.appendChild(ov)
}

window.__chatClose = function () {
  const p = document.getElementById('cmPanel')
  if (p) p.remove()
}
window.__chatSend = function () { send('') }
window.__chatAsk = function (q) { send(q) }
/* 照片：只选图片，手机会同时给「拍照 / 相册」两个入口 */
window.__chatPickImg = function () {
  const inp = document.createElement('input')
  inp.type = 'file'; inp.accept = 'image/*'; inp.multiple = true
  inp.onchange = () => {
    _pendingImages = Array.from(inp.files || []).filter((f) => f.type && f.type.indexOf('image/') === 0)
    renderPending()
  }
  inp.click()
}
/* 文件：独立入口，选 PDF / Word / TXT 等文档（手机上不会只弹相机）*/
window.__chatPickFile = function () {
  const inp = document.createElement('input')
  inp.type = 'file'
  inp.accept = '.pdf,.txt,.md,.csv,.doc,.docx,.xls,.xlsx,application/pdf,text/plain,application/msword'
  inp.multiple = true
  inp.onchange = () => {
    _pendingFiles = Array.from(inp.files || [])
    renderPending()
  }
  inp.click()
}
/* 兼容旧调用 */
window.__chatPick = window.__chatPickImg

/* 待发附件：缩略图可删除（与识别页输入栏一致的体验） */
function renderPending() {
  const imgs = document.getElementById('cmImgs')
  if (imgs) {
    if (!_pendingImages.length) { imgs.innerHTML = ''; }
    else {
      imgs.innerHTML = _pendingImages.map((f, i) =>
        `<span class="cm-thumb"><img src="${URL.createObjectURL(f)}"/><span class="cm-del" data-i="${i}">×</span></span>`
      ).join('')
      Array.prototype.forEach.call(imgs.querySelectorAll('.cm-del'), function (btn) {
        btn.onclick = function () {
          _pendingImages.splice(Number(btn.getAttribute('data-i')), 1)
          renderPending()
        }
      })
    }
  }
  const filesBox = document.getElementById('cmFiles')
  if (filesBox) {
    if (!_pendingFiles.length) { filesBox.innerHTML = ''; }
    else {
      filesBox.innerHTML = _pendingFiles.map((f, i) =>
        `<span class="cm-filechip" title="${(f.name || '').replace(/"/g, '')}">📎 <span class="cm-fname">${(f.name || '文件').replace(/</g, '&lt;')}</span><span class="cm-fdel" data-i="${i}">×</span></span>`
      ).join('')
      Array.prototype.forEach.call(filesBox.querySelectorAll('.cm-fdel'), function (btn) {
        btn.onclick = function () {
          _pendingFiles.splice(Number(btn.getAttribute('data-i')), 1)
          renderPending()
        }
      })
    }
  }
}

/* 读取文本文件（txt/md/csv）为纯文本；二进制文件返回文件名说明。限制长度避免撑爆请求。 */
async function fileToContext(f) {
  const name = f.name || '文件'
  const isText = /\.(txt|md|csv|json|log)$/i.test(name) || (f.type && f.type.indexOf('text/') === 0)
  if (isText) {
    try {
      const txt = await f.text()
      const trimmed = txt.length > 12000 ? txt.slice(0, 12000) + '\n…（内容过长已截断）' : txt
      return `【附件：${name}】\n${trimmed}`
    } catch (e) { /* 读取失败则退化为文件名 */ }
  }
  return `【附件：${name}（${(f.type || '文档')}，请主要依据图鉴与联网资料作答）】`
}

/* ---------- 语音输入（Web Speech API，中文）----------
 * 点击开始识别，再点一次结束；识别结果写入输入框并自动发送。
 * 浏览器不支持时降级为文字输入，不阻断对话。 */
let _recognition = null
let _recognizing = false
function _micState(on) {
  const b = document.getElementById('cmMic')
  if (b) { b.classList.toggle('recording', on); b.textContent = on ? '⏹' : '🎤' }
  const inp = document.getElementById('cmText')
  if (inp) inp.placeholder = on ? '正在聆听…再说一次即可结束' : '输入问题、说话，或上传水下照片…'
}
window.__chatVoice = function () {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition
  if (!SR) {
    _history.push({ role: 'assistant', content: '当前浏览器不支持语音输入，请用文字输入（或换用 Chrome / Edge）。' })
    render()
    return
  }
  if (_recognizing) { if (_recognition) _recognition.stop(); return }
  try {
    const rec = new SR()
    rec.lang = 'zh-CN'
    rec.interimResults = true
    rec.continuous = false
    let finalText = ''
    rec.onstart = () => { _recognizing = true; _micState(true) }
    rec.onresult = (e) => {
      let interim = ''
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i]
        if (r.isFinal) finalText += r[0].transcript
        else interim += r[0].transcript
      }
      const inp = document.getElementById('cmText')
      if (inp) inp.value = finalText + interim
    }
    rec.onerror = (ev) => {
      _recognizing = false; _micState(false)
      if (ev.error !== 'no-speech' && ev.error !== 'aborted') {
        _history.push({ role: 'assistant', content: '语音识别失败：' + ev.error + '（请检查麦克风权限）' })
        render()
      }
    }
    rec.onend = () => {
      _recognizing = false; _micState(false)
      const text = finalText.trim()
      if (text) {
        const inp = document.getElementById('cmText')
        if (inp) inp.value = text
        setTimeout(() => send(''), 120)   // 语音识别完成 → 自动提问
      }
    }
    _recognition = rec
    rec.start()
  } catch (e) {
    _recognizing = false; _micState(false)
    _history.push({ role: 'assistant', content: '无法启动语音输入：' + (e && e.message) })
    render()
  }
}
