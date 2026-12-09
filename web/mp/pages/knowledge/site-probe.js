/**
 * 点位气候研判面板：输入/定位经纬度 → 调 NOAA 原始数据 → 出保育建议
 * 数据来自 /climate（实时 NOAA CRW，降级时 Open-Meteo 按 CRW 定义重算）
 * 与 /climate/profile（投放窗口规则）。纯浏览器 DOM，入口在珊瑚科普页。
 */
let _probeInjected = false

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
}

// NOAA CRW 官方档案覆盖 1985–2026 共 42 年；下拉框按当前年份动态生成，
// 不再写死 5 个年份。历史年由服务端 climate_index.json 兜底。
function yearOptions() {
  const now = new Date().getFullYear()
  const end = Math.max(now, 2026)
  let out = ''
  for (let y = end; y >= 1985; y--) out += '<option>' + y + '</option>'
  return out
}

const PROBE_STYLE = `
.sp-panel{position:fixed;left:0;right:0;bottom:0;top:44px;background:#f5f9ff;z-index:9600;
 display:flex;flex-direction:column;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}
.sp-head{display:flex;justify-content:space-between;align-items:center;padding:14px 16px;
 background:linear-gradient(135deg,#2E6EAE,#3D87D6);color:#fff;flex:none}
.sp-title{font-size:16px;font-weight:700}.sp-sub{font-size:10.5px;opacity:.85;margin-top:2px}
.sp-close{background:rgba(255,255,255,.18);border:0;color:#fff;width:30px;height:30px;border-radius:50%;font-size:16px;cursor:pointer}
.sp-body{flex:1;overflow-y:auto;padding:14px}
.sp-card{background:#fff;border-radius:14px;padding:14px;margin-bottom:12px;box-shadow:0 1px 6px rgba(16,35,31,.07)}
.sp-card-t{font-size:13px;font-weight:700;color:#12233f;margin-bottom:10px;display:flex;align-items:center;justify-content:space-between}
.sp-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.sp-row input{flex:1;min-width:80px;border:1px solid #dce6f2;border-radius:9px;padding:8px 10px;font-size:13px;outline:none}
.sp-row select{border:1px solid #dce6f2;border-radius:9px;padding:8px;font-size:13px;background:#fff}
.sp-btn{border:0;border-radius:9px;padding:9px 13px;font-size:12px;font-weight:700;cursor:pointer}
.sp-btn.primary{background:linear-gradient(135deg,#3D87D6,#6FB0E4);color:#fff}
.sp-btn.ghost{background:#e3f2fd;color:#1565c0}
.sp-hint{font-size:10.5px;color:#8a99a8;margin-top:8px;line-height:1.6}
.sp-kv{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.sp-kv div{background:#f5f8fb;border-radius:10px;padding:9px 8px;text-align:center}
.sp-kv b{display:block;font-size:16px;color:#12233f}
.sp-kv span{font-size:9.5px;color:#8a99a8}
.sp-tb{width:100%;border-collapse:collapse;font-size:11.5px;margin-top:4px}
.sp-tb th,.sp-tb td{padding:6px 4px;text-align:center;border-bottom:1px solid #eef2f6;color:#33475b}
.sp-tb th{color:#8a99a8;font-weight:600;font-size:10.5px}
.sp-adv{font-size:12px;color:#33475b;line-height:1.75;margin-top:4px}
.sp-adv div{padding:5px 0;border-bottom:1px dashed #eef2f6}
.sp-adv div:last-child{border-bottom:0}
.sp-res{font-size:10px;color:#b0bcc8;line-height:1.6;margin-top:8px}
.sp-loading{text-align:center;color:#3D87D6;font-size:12px;padding:26px 0}
`

function probePanelHtml() {
  return `
  <div class="sp-head"><div><div class="sp-title">🗺 点位气候研判</div>
    <div class="sp-sub">选经纬度 → 调 NOAA 原始数据 → 出保育建议</div></div>
    <button class="sp-close" onclick="window.__probeClose()">✕</button></div>
  <div class="sp-body">
    <div class="sp-card">
      <div class="sp-card-t">查询点位</div>
      <div class="sp-row">
        <input id="spLat" placeholder="纬度 如 16.83" value="16.83" />
        <input id="spLon" placeholder="经度 如 112.34" value="112.34" />
      </div>
      <div class="sp-row" style="margin-top:8px">
        <select id="spYear">${yearOptions()}</select>
        <button class="sp-btn ghost" onclick="window.__probeLocate()">📍 我的位置</button>
        <button class="sp-btn primary" onclick="window.__probeQuery()">查询 NOAA</button>
      </div>
      <div class="sp-hint">支持南海 / 珊瑚三角任意经纬度；格点外自动降级为卫星 SST 按 NOAA CRW 定义重算，并标注数据口径。</div>
    </div>
    <div id="spResult"></div>
  </div>`
}

function probeMountStyle() {
  if (_probeInjected) return
  const st = document.createElement('style')
  st.textContent = PROBE_STYLE
  document.head.appendChild(st)
  _probeInjected = true
}

window.__probeClose = function () {
  const p = document.getElementById('spPanel')
  if (p) p.remove()
}

window.__probeOpen = function () {
  probeMountStyle()
  if (document.getElementById('spPanel')) return
  const la = (typeof window !== 'undefined') ? window.__lastAnalysis : null
  const p = document.createElement('div')
  p.id = 'spPanel'
  p.className = 'sp-panel'
  p.innerHTML = probePanelHtml()
  document.body.appendChild(p)
  if (la && la.lat != null && la.lon != null) {
    const a = document.getElementById('spLat'), b = document.getElementById('spLon')
    if (a) a.value = la.lat
    if (b) b.value = la.lon
  }
}

window.__probeLocate = function () {
  if (!navigator.geolocation) { window.__probeHint('浏览器不支持定位，请手动填写经纬度'); return }
  navigator.geolocation.getCurrentPosition((pos) => {
    const a = document.getElementById('spLat'), b = document.getElementById('spLon')
    if (a) a.value = pos.coords.latitude.toFixed(4)
    if (b) b.value = pos.coords.longitude.toFixed(4)
    window.__probeHint('已填入当前位置，点「查询 NOAA」继续')
  }, () => window.__probeHint('定位未授权，请手动填写经纬度'), { timeout: 10000 })
}

window.__probeHint = function (msg) {
  const box = document.getElementById('spResult')
  if (box) box.innerHTML = '<div class="sp-card"><div class="sp-hint">' + esc(msg) + '</div></div>'
}

function adviceFor(d, prof) {
  const dhw = Number(d.dhwMax) || 0
  const baa = Number(d.baa) || 0
  const hist = d.history || []
  const alertY = hist.filter((r) => (Number(r.baa) || 0) >= 2).map((r) => r.year)
  const avoid = (prof && prof.avoidMonths) || []
  const out = []
  if (dhw >= 8) out.push('DHW ≥ 8，达到严重白化风险：立即暂停苗种投放，启动应急监测与白化复核。')
  else if (dhw >= 4) out.push('DHW ≥ 4，进入白化警戒：暂缓投放，优先核查热异常来源与现场白化比例。')
  else out.push('DHW ' + dhw.toFixed(2) + '，热压力处于较低区间：可维持季度监测，择机开展小规模试点投放。')
  if (baa >= 2) out.push('NOAA 官方预警等级为「' + esc(d.baaLabel || '') + '」，需将该点位纳入重点巡护名单。')
  if (avoid.length) out.push('历史档案显示应避开 ' + avoid.join('、') + ' 月投放，优先选择热压力回落窗口。')
  if (alertY.length) out.push('近 ' + hist.length + ' 年有 ' + alertY.length + ' 年达白化警戒（' + alertY.join('、') + '），建议连续监测而非单次评估。')
  if (!d.live) out.push('当前为降级/档案数据，建议以现场实测温度复核后再做决策。')
  return out.map((s) => '<div>• ' + s + '</div>').join('')
}

function resilienceFor(d) {
  const dhw = Number(d.dhwMax) || 0
  const baa = Number(d.baa) || 0
  const hist = d.history || []
  const alertN = hist.filter((r) => (Number(r.dhwMax) || 0) >= 4).length
  const heat = Math.min(1, dhw / 8) * 40
  const bleach = Math.min(1, baa / 4) * 25
  const history = hist.length ? alertN / hist.length * 15 : 7.5
  const score = Math.max(0, Math.min(100, Math.round(100 - heat - bleach - history)))
  return { score, label: score >= 70 ? '高' : score >= 45 ? '中' : '低' }
}

window.__probeQuery = async function () {
  const lat = Number((document.getElementById('spLat') || {}).value)
  const lon = Number((document.getElementById('spLon') || {}).value)
  const year = Number((document.getElementById('spYear') || {}).value) || 2026
  const box = document.getElementById('spResult')
  if (!isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
    window.__probeHint('经纬度不合法：纬度 -90~90，经度 -180~180')
    return
  }
  box.innerHTML = '<div class="sp-card"><div class="sp-loading">正在调取 NOAA 原始数据…</div></div>'
  try {
    const [cr, pr] = await Promise.all([
      fetch('/climate?lat=' + lat + '&lon=' + lon + '&year=' + year),
      fetch('/climate/profile?lat=' + lat + '&lon=' + lon),
    ])
    const d = await cr.json()
    let prof = {}
    try { prof = await pr.json() } catch (e) {}
    if (!d.ok) {
      box.innerHTML = '<div class="sp-card"><div class="sp-hint">该坐标不在数据覆盖范围内：' + esc(d.reason || '请换点查询') + '</div></div>'
      return
    }
    const rs = resilienceFor(d)
    const hist = d.history || []
    const rows = hist.map((r) => '<tr><td>' + esc(r.year) + '</td><td>' + Number(r.dhwMax).toFixed(2)
      + '</td><td>' + esc(r.baa) + '</td><td>' + (Number(r.baa) >= 3 ? '警报' : Number(r.baa) >= 2 ? '警戒' : '正常') + '</td></tr>').join('')
    box.innerHTML = `
      <div class="sp-card">
        <div class="sp-card-t">原始数据 · ${esc(String(d.year || ''))} <span style="font-size:10px;color:#2e7d32;font-weight:600">${d.live ? '实时数据' : '档案 / 降级数据'}</span></div>
        <div class="sp-kv">
          <div><b>${Number(d.dhwMax).toFixed(2)}</b><span>DHW 峰值 ℃-周</span></div>
          <div><b>${esc(d.baaLabel || '')}</b><span>NOAA BAA 等级</span></div>
          <div><b>${Number(d.hotspotMax).toFixed(2)}</b><span>HotSpot 最大值 ℃</span></div>
          <div><b>${Number(d.sstMax).toFixed(1)}</b><span>SST 最高 ℃</span></div>
          <div><b>${esc(d.daysDhwGe4)}</b><span>DHW≥4 天数</span></div>
          <div><b>${esc(d.daysDhwGe8)}</b><span>DHW≥8 天数</span></div>
        </div>
        <div class="sp-hint">格点 ${esc((d.gridCell || {}).lat)}°N, ${esc((d.gridCell || {}).lon)}°E · 峰值日期 ${esc(d.peakDate || '—')}<br>□ ${esc(d.anomalyNote || '')} · 口径：${esc(d.source || '')}</div>
      </div>
      <div class="sp-card">
        <div class="sp-card-t">逐年原始档案 <span style="font-size:10px;color:#8a99a8">${esc(d.availableYears ? d.availableYears.join(' / ') : '')}</span></div>
        <table class="sp-tb"><thead><tr><th>年份</th><th>DHW 峰值</th><th>BAA</th><th>判读</th></tr></thead><tbody>${rows || '<tr><td colspan="4">无历史档案</td></tr>'}</tbody></table>
        <div class="sp-hint">气候韧性指数：<b style="color:#2E6EAE;font-size:14px">${rs.score}</b> 分（${rs.label}）— 由当年热压力、官方预警等级与历史白化年份折算。</div>
      </div>
      <div class="sp-card">
        <div class="sp-card-t">🌱 该点位保育建议</div>
        <div class="sp-adv">${adviceFor(d, prof)}</div>
        <div class="sp-res">建议由规则引擎基于 NOAA 原始数据生成，仅供管护参考；现场决策请结合实测与专家复核。</div>
      </div>`
  } catch (e) {
    box.innerHTML = '<div class="sp-card"><div class="sp-hint">查询失败：' + esc(e && e.message) + '</div></div>'
  }
}
