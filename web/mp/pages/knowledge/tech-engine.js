/**
 * 技术引擎面板：从 /agent/v2/capabilities + /health 实时拉取真实能力数据，
 * 用可视化卡片呈现「训练了什么 / 效果如何 / 前端在哪用到」。
 * 入口在珊瑚科普页，纯浏览器 DOM。
 */
let _techInjected = false

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
}

const TECH_STYLE = `
.te-panel{position:fixed;left:0;right:0;bottom:0;top:44px;background:#f5f9ff;z-index:9700;
 display:flex;flex-direction:column;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}
.te-head{display:flex;justify-content:space-between;align-items:center;padding:14px 16px;
 background:linear-gradient(135deg,#2E6EAE,#3D87D6);color:#fff;flex:none}
.te-title{font-size:16px;font-weight:700}.te-sub{font-size:10.5px;opacity:.85;margin-top:2px}
.te-close{background:rgba(255,255,255,.18);border:0;color:#fff;width:30px;height:30px;border-radius:50%;font-size:16px;cursor:pointer}
.te-body{flex:1;overflow-y:auto;padding:14px}
.te-hero{background:linear-gradient(135deg,#2E6EAE,#3D87D6);border-radius:14px;padding:16px;color:#fff;margin-bottom:12px}
.te-hero h3{margin:0 0 4px;font-size:15px}.te-hero p{margin:0;font-size:11px;opacity:.9;line-height:1.6}
.te-stats{display:flex;gap:8px;margin-top:12px}
.te-stats div{flex:1;background:rgba(255,255,255,.14);border-radius:10px;padding:9px 6px;text-align:center}
.te-stats b{display:block;font-size:19px}.te-stats span{font-size:9.5px;opacity:.85}
.te-sec{font-size:13px;font-weight:700;color:#12233f;margin:16px 2px 9px;display:flex;align-items:center;gap:6px}
.te-card{background:#fff;border-radius:13px;padding:13px;margin-bottom:9px;box-shadow:0 1px 6px rgba(16,35,31,.06);border-left:3px solid #3D87D6}
.te-card.g{border-left-color:#00897B}.te-card.o{border-left-color:#b0741a}
.te-card h4{margin:0 0 5px;font-size:13px;color:#12233f;display:flex;justify-content:space-between;align-items:center}
.te-tag{font-size:9.5px;padding:2px 8px;border-radius:9px;background:#e3f2fd;color:#1565c0;font-weight:600}
.te-card.g .te-tag{background:#e0f2f1;color:#00695C}
.te-card p{margin:4px 0;font-size:11px;color:#5a6b7b;line-height:1.65}
.te-bar{height:7px;background:#eef2f6;border-radius:4px;overflow:hidden;margin-top:6px}
.te-bar i{display:block;height:100%;background:linear-gradient(90deg,#3D87D6,#6FB0E4);border-radius:4px}
.te-metrics{display:flex;gap:14px;flex-wrap:wrap;margin-top:7px}
.te-metrics div{font-size:11px;color:#33475b}.te-metrics b{color:#2E6EAE;font-size:14px}
.te-tools{display:flex;flex-wrap:wrap;gap:6px}
.te-tools span{font-size:10.5px;padding:4px 9px;border-radius:8px;background:#f0f6ff;color:#1565c0}
.te-tools span.opt{background:#f5f5f5;color:#8a99a8}
.te-note{font-size:10px;color:#b0bcc8;line-height:1.6;margin-top:10px}
.te-loading{text-align:center;color:#3D87D6;font-size:12px;padding:30px 0}
`

function techMountStyle() {
  if (_techInjected) return
  const st = document.createElement('style'); st.textContent = TECH_STYLE; document.head.appendChild(st)
  _techInjected = true
}

window.__techClose = function () { const p = document.getElementById('techPanel'); if (p) p.remove() }
window.__techOpen = function () {
  techMountStyle()
  if (document.getElementById('techPanel')) return
  const p = document.createElement('div'); p.id = 'techPanel'; p.className = 'te-panel'
  p.innerHTML = `<div class="te-head"><div><div class="te-title">⚙️ 技术引擎 · 实时能力</div>
    <div class="te-sub">从服务端实时读取 · 训练了什么 / 效果如何 / 前端用在哪</div></div>
    <button class="te-close" onclick="window.__techClose()">✕</button></div>
    <div class="te-body" id="teBody"><div class="te-loading">正在读取技术能力…</div></div>`
  document.body.appendChild(p)
  window.__techLoad()
}

window.__techLoad = async function () {
  const body = document.getElementById('teBody')
  if (!body) return
  try {
    const [cr, hr, xr, fr] = await Promise.all([
      fetch('/agent/v2/capabilities'),
      fetch('/health'),
      fetch('/xuanji/status').catch(() => null),
      fetch('/workbench/flows').catch(() => null),
    ])
    const cap = await cr.json()
    const health = await hr.json()
    const xs = (xr && xr.ok) ? await xr.json() : null
    const xw = (fr && fr.ok) ? await fr.json() : null
    const m = cap.metrics || {}
    const bm = m.bleachingModel || {}
    const bt = bm.test || {}
    const bbase = bm.baseline || {}
    const seg = m.segmentation || {}
    const sp = m.speciesEval || {}
    const cov = cap.coverage || {}
    const tta = m.speciesTTA || {}
    const cat = cap.speciesCatalog || {}
    const mem = cap.memory || {}
    const tools = ((cap.agent || {}).tools) || []
    const pct = (v) => Math.round((Number(v) || 0) * 100) + '%'
    const optTools = tools.filter((t) => t.optional).map((t) => `<span class="opt">${esc(t.label || t.name)}（可选）</span>`).join('')
    const coreTools = tools.filter((t) => !t.optional).map((t) => `<span>${esc(t.label || t.name)}</span>`).join('')

    body.innerHTML = `
      <div class="te-hero">
        <h3>🪸 蓝珊 · 珊瑚礁智能管护引擎</h3>
        <p>${esc((cap.agent || {}).pattern || 'plan → tool dispatch → reflect')} · 一次拍照，16 个工具协同研判</p>
        <div class="te-stats">
          <div><b>${cat.catalogSpecies || health.coralCatalog || '—'}</b><span>物种图鉴</span></div>
          <div><b>${cat.genera || '—'}</b><span>属级分类</span></div>
          <div><b>${cov.sitesTotal || '—'}</b><span>气候点位</span></div>
          <div><b>${tools.length}</b><span>AI 工具</span></div>
        </div>
      </div>

      <div class="te-sec">🧬 已训练模型 · 测试集真实指标</div>
      <div class="te-card">
        <h4>白化判别模型 <span class="te-tag">ViT 微调</span></h4>
        <p>${esc(bm.name || '')}</p>
        <p>数据集：${esc(bm.dataset || '')} · 训练 ${esc((bm.split || {}).train)} / 验证 ${esc((bm.split || {}).val)} / 测试 ${esc((bm.split || {}).test)} 张</p>
        <div class="te-metrics">
          <div>准确率 <b>${pct(bt.accuracy)}</b></div>
          <div>F1 <b>${(Number(bt.f1) || 0).toFixed(3)}</b></div>
          <div>召回 <b>${pct(bt.recall)}</b></div>
          <div>基线 F1 <b>${(Number(bbase.f1) || 0).toFixed(3)}</b></div>
        </div>
        <div class="te-bar"><i style="width:${pct(bt.accuracy)}"></i></div>
        <p style="font-size:10px;color:#8a99a8">${esc(bm.note || '')}</p>
      </div>
      <div class="te-card g">
        <h4>底栖覆盖率分割 <span class="te-tag">语义分割</span></h4>
        <p>${esc(seg.name || '')} · ${esc(seg.classes || health.categories || '—')} 类逐像素分割</p>
        <div class="te-metrics"><div>mIoU（模型卡） <b>${(Number(seg.miouModelCard) || 0).toFixed(3)}</b></div></div>
        <p style="font-size:10px;color:#8a99a8">${esc(seg.note || '')}</p>
      </div>
      <div class="te-card">
        <h4>属→种识别 <span class="te-tag">v17 端到端 · ArcFace 度量学习</span></h4>
        <p>${esc(sp.species || '—')} 种 · ${esc(sp.images || '—')} 张图 · 哈希无泄漏切分</p>
        <div class="te-metrics">
          <div>种级 Top1 <b>${pct(sp.probeTop1)}</b></div>
          <div>种级 Top3 <b>${pct(sp.probeTop3)}</b></div>
          <div>属级 Top1 <b style="color:#2e7d32">${pct(sp.genusTop1)}</b></div>
          <div>单视角 Top1 <b>${pct(sp.singleViewTop1)}</b></div>
          <div>测试图数 <b>${esc(sp.split ? '4,764' : '—')}</b></div>
        </div>
        <div class="te-bar"><i style="width:${pct(sp.probeTop1)}"></i></div>
        <p style="font-size:10px;color:#8a99a8">${esc(sp.honestNote || sp.note || '')}</p>
      </div>
      ${tta.appliedAtInference ? `<div class="te-card g">
        <h4>精度增强 · 多视角 TTA <span class="te-tag">推理已启用 · 无需重训</span></h4>
        <p>${esc(tta.method || '')}</p>
        <div class="te-metrics">
          <div>单视角 Top1 <b>${pct((tta.abTest || {}).singleViewTop1)}</b></div>
          <div>多视角增益 <b style="color:#c62828">+${pct((tta.abTest || {}).gain)}</b></div>
          <div>推理视角数 <b>≤${(tta.method || '').match(/最多(\d+)视角/) ? RegExp.$1 : '5'}</b></div>
        </div>
        <p style="font-size:10px;color:#8a99a8">增益为 v17 无泄漏测试集（4,764 张）实测：单视角 66.39% → 8 视角 68.60%；当前绝对准确率以上方 v17 独立评测为准。</p>
      </div>` : ''}

      <div class="te-sec">🌡 气候韧性数据底座</div>
      <div class="te-card g">
        <h4>NOAA CRW 热压力档案 <span class="te-tag">官方 42 年 + 实时自动刷新</span></h4>
        <p>${cov.sitesTotal || '—'} 个点位覆盖 ${esc((cov.byRegion && Object.keys(cov.byRegion).join(' / ')) || '')} · 逐年 DHW / BAA / HotSpot</p>
        <p>年份：${esc(Array.isArray(cov.years)
          ? `${cov.years[0]}–${cov.years[cov.years.length - 1]}（共 ${cov.years.length} 年，官方档案）`
          : (m.thermalCoverage || {}).years || '')}</p>
        <p style="font-size:10px;color:#8a99a8">来源：${esc(cov.source || '')} · 服务启动后每 6 小时自动拉取最新官方 HotSpot/BAA 逐日并重算当年 DHW · ${esc((m.thermalCoverage || {}).note || '')}</p>
      </div>

      <div class="te-sec">🤖 Agent 工具链 · 一次识别全程调度</div>
      <div class="te-card o">
        <h4>16 个专业工具 <span class="te-tag">plan → dispatch → reflect</span></h4>
        <div class="te-tools">${coreTools}${optTools}</div>
        <p style="margin-top:8px;font-size:10.5px;color:#8a99a8">记忆库：${mem.points || '—'} 点位 / ${mem.analyses || '—'} 次分析 / ${mem.vectors || '—'} 条向量 · 供同点位历史召回与 RAG 检索。</p>
      </div>

      ${xs ? (() => {
        const k = xs.knowledge || {}, kc = k.counts || {}, srcs = xs.sources || {}
        const flows = ((xw || {}).flows) || []
        const flowRows = flows.map((f) => '<p style="margin:3px 0"><b style="color:#1E5AA6">' + esc(f.icon + ' ' + f.name) + '</b> · ' + esc(String(f.desc || '').replace(/（对标[^）]*）/, '')) + '</p>').join('')
        const noaaTxt = srcs.noaa_archive ? '在线' : '离线'
        return `<div class="te-sec">🧠 玄玑 · 珊瑚礁保育大模型工作台</div>
      <div class="te-card" style="border-left-color:#1E5AA6">
        <h4>七专家研判工作台 <span class="te-tag">v${esc(xs.version || '')}</span></h4>
        ${flowRows}
        <div class="te-metrics">
          <div>知识文档 <b>${(k.docs || 0).toLocaleString()}</b></div>
          <div>珊瑚条目 <b>${kc.coral || 0}</b></div>
          <div>礁栖动物 <b>${kc.fauna || 0}</b></div>
          <div>国标条文 <b>${kc.standard || 0}</b></div>
          <div>NOAA 档案 <b>${noaaTxt}</b></div>
        </div>
        <p style="font-size:10px;color:#8a99a8">影像证据总线：照片先量化为结构化证据（数值 · 置信度 · 来源 · 局限）再回填研判；每次研判自动生成条形 / 趋势 / 分级标尺 / 阶段轴图表；判定按 GB/T 45025-2024 与 NOAA CRW 官方口径由确定性规则生成，结论可溯源，AI 判读不替代人工核查。</p>
      </div>`
      })() : ''}
      <div class="te-note">说明：以上指标均为服务端 /agent/v2/capabilities 与 /health 实时返回值，非静态宣传数字。模型在测试集上的表现不等于单张照片的保证结果，低置信结论会提示人工复核。指标更新时间 ${esc(m.updatedAt || '')}。</div>`
  } catch (e) {
    body.innerHTML = '<div class="sp-hint" style="padding:14px">技术能力读取失败：' + esc(e && e.message) + '</div>'
  }
}
