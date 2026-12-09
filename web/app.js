/* 蓝珊 · 珊瑚卫士 网页版前端
 * 说明：本页由 AI 服务自己托管（GET / -> web/index.html），调用同一套接口，
 *      因此结果与微信小程序完全一致（同一后端、同一模型）。
 * 接口：GET /health、GET /sample、POST /analyze(multipart: file, lat, lon, year)
 */
// 不做地域限定：任何珊瑚礁海域都可识别。可手输经纬度或用浏览器定位。
// 如需预设点位，可在下方按 { lat, lon, name } 自行添加常去礁区。
let SITES = [];   // 从后端 /agent/v2/sites 动态加载（南海 / 珊瑚三角 39 个监测点位）
const QUICK_YEARS = [2026, 2025, 2024, 2023, 2022];
// 全球范围（NOAA CRW 热应激数据全球覆盖），不再限定单一海域
const GRID = { latMin: -90, latMax: 90, lonMin: -180, lonMax: 180 };
const ALL_YEARS = Array.from({ length: 2026 - 1985 + 1 }, (_, i) => 2026 - i);

const API = location.origin;      // 与服务同源（部署到别的域名时也一致）

/* 访问令牌：服务端设了 CORAL_API_TOKEN 时，用 ?token=xxx 打开本页，或先
   localStorage.setItem('coral_token','xxx')。留空则不带（默认部署行为）。 */
const CORAL_TOKEN = (function () {
  try {
    const q = new URLSearchParams(location.search).get('token');
    if (q) { localStorage.setItem('coral_token', q); return q; }
    return localStorage.getItem('coral_token') || '';
  } catch (e) { return ''; }
})();
const AUTH_HEADERS = CORAL_TOKEN ? { 'X-API-Token': CORAL_TOKEN } : {};
const $ = (id) => document.getElementById(id);

const state = {
  file: null,
  // SITES 可能为空（不做地域限定）：这里必须容错，否则顶层抛错会让整页 JS 失效
  lat: SITES.length ? SITES[0].lat : null,
  lon: SITES.length ? SITES[0].lon : null,
  siteIndex: 0,
  year: 2026,   // 默认最新可用年份（NOAA CRW 含 2026 近实时）；历史年份可在页面切换
  month: 0,     // 0=全年，1–12=指定月份（NOAA 热压力按月查询）
  scene: 'auto',// 跨场景识别：auto/aquarium/reef/lab/pond
  yearIsQuick: true,
  busy: false,
  years: ALL_YEARS.slice(),
  sampleIndex: 0,
};

/* ---------------- 点位加载（后端动态） ---------------- */
async function loadSites() {
  try {
    const r = await fetch(API + '/agent/v2/sites', { headers: Object.assign({}, AUTH_HEADERS) });
    const d = await r.json();
    const items = d.items || [];
    if (!items.length) return;
    SITES = items.map((s) => ({ name: s.nameCn || s.id, lat: s.lat, lon: s.lon,
                                region: s.region, level: s.level, dhw: s.dhwMax }));
    // 默认落在南海点位（保育业务主战场），让气候与优先级默认就有结论
    const idx = SITES.findIndex((s) => /南海/.test(s.region || ''));
    state.siteIndex = idx >= 0 ? idx : 0;
    state.lat = SITES[state.siteIndex].lat;
    state.lon = SITES[state.siteIndex].lon;
    renderSites();
    const s = SITES[state.siteIndex];
    $('siteMsg').textContent = `默认：${s.name}（${s.lat}°N, ${s.lon}°E）· 共 ${SITES.length} 个监测点位，` +
      `覆盖南海与珊瑚三角；也可手动输入经纬度。`;
  } catch (e) { /* 拿不到点位就保持手输模式 */ }
}

/* ---------------- 服务状态 ---------------- */
async function checkHealth() {
  const el = $('svcStatus');
  try {
    const r = await fetch(API + '/health');
    const h = await r.json();
    const ok = h.status === 'ok' && h.segmentation === 'loaded';
    el.textContent = ok ? `服务正常 · ${h.device}` : '服务异常';
    el.className = 'status ' + (ok ? 'ok' : 'bad');
    $('footVer').textContent =
      `模型：分割 ${h.segModel || '-'}｜白化 ${h.segCalibrated ? '已校准' : '未校准'}` +
      `｜计数 ${h.coralCounter || '-'}｜共识第二模型 ${h.bleachAlt || '-'}`;
    if (!ok) showState('AI 服务未就绪：请先在电脑上运行 serve_fusion.py', true);
  } catch (e) {
    el.textContent = '连不上服务';
    el.className = 'status bad';
    showState('连不上 AI 服务。请确认已运行 serve_fusion.py --host 0.0.0.0 --port 8000', true);
  }
}

/* ---------------- 点位 / 年份 ---------------- */
function renderSites() {
  const box = $('siteChips');
  box.innerHTML = '';
  SITES.forEach((s, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip' + (i === state.siteIndex ? ' active' : '');
    b.textContent = s.name;
    b.onclick = () => {
      state.siteIndex = i; state.lat = s.lat; state.lon = s.lon;
      $('siteMsg').textContent = `已选：${s.name}（${s.lat}°N, ${s.lon}°E）`;
      renderSites();
    };
    box.appendChild(b);
  });
}

function renderYears() {
  const box = $('yearChips');
  box.innerHTML = '';
  QUICK_YEARS.forEach((y) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip' + (state.yearIsQuick && state.year === y ? ' active' : '');
    b.textContent = String(y);
    b.onclick = () => setYear(y, true);
    box.appendChild(b);
  });
  const pick = document.createElement('button');
  pick.type = 'button';
  const nonQuick = !state.yearIsQuick;
  pick.className = 'chip pick' + (nonQuick ? ' active' : '');
  pick.textContent = nonQuick ? String(state.year) : '其他年份 ▾';
  pick.onclick = () => { $('yearSelect').focus(); $('yearSelect').click(); };
  box.appendChild(pick);

  const sel = $('yearSelect');
  sel.innerHTML = '';
  state.years.forEach((y) => {
    const o = document.createElement('option');
    o.value = String(y); o.textContent = String(y) + ' 年';
    sel.appendChild(o);
  });
  sel.value = String(state.year);
  const ys = state.years.slice().sort((a, b) => a - b);
  $('yearMsg').textContent =
    `可选 ${state.years.length} 年（${ys[0]}–${ys[ys.length - 1]}，含 NOAA 近实时）`;
}

function setYear(y, quick) {
  state.year = y;
  state.yearIsQuick = quick || QUICK_YEARS.includes(y);
  $('yearSelect').value = String(y);
  renderYears();
}

/* ---------------- 图片 ---------------- */
function bindUpload() {
  const zone = $('dropZone'), input = $('fileInput');
  // 原生透明 input 已覆盖上传区：点击落在 input 上时不再重复触发
  zone.onclick = (e) => { if (e.target === input) return; input.click(); };
  input.onchange = () => input.files[0] && useFile(input.files[0]);
  ['dragenter', 'dragover'].forEach((ev) => zone.addEventListener(ev, (e) => {
    e.preventDefault(); zone.classList.add('over');
  }));
  ['dragleave', 'drop'].forEach((ev) => zone.addEventListener(ev, (e) => {
    e.preventDefault(); zone.classList.remove('over');
  }));
  zone.addEventListener('drop', (e) => {
    const f = e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) useFile(f);
  });
  $('clearImg').onclick = (e) => {
    e.stopPropagation();
    state.file = null; input.value = '';
    $('previewWrap').classList.add('hidden');
    $('pickWrap').classList.remove('hidden');
  };
  $('sampleBtn').onclick = loadSample;
}

function useFile(file) {
  if (!file.type.startsWith('image/')) return showState('请选择图片文件', true);
  state.file = file;
  const url = URL.createObjectURL(file);
  $('preview').src = url;
  $('previewWrap').classList.remove('hidden');
  $('pickWrap').classList.add('hidden');
  hideState();
}

async function loadSample() {
  // 与小程序版同一张礁盘认证示例图（大片硬珊瑚 + 鱼群 + 底栖动物，
  // 多目标识别效果最好）；获取失败时回落到服务端示例图库
  $('sampleHint').textContent = '正在取示例图片…';
  try {
    const r = await fetch(`${API}/mp/assets/img/demo-reef.jpg?v=20261201d`);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const blob = await r.blob();
    const f = new File([blob], 'demo_reef.jpg', { type: blob.type || 'image/jpeg' });
    useFile(f);
    $('sampleHint').textContent = '已载入礁盘示例图（珊瑚 + 鱼群，可反复点）';
  } catch (e1) {
    try {
      const r = await fetch(`${API}/sample?index=${state.sampleIndex}&set=CORAL`);
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const blob = await r.blob();
      const f = new File([blob], `sample_${state.sampleIndex}.jpg`, { type: blob.type || 'image/jpeg' });
      useFile(f);
      state.sampleIndex += 1;
      $('sampleHint').textContent = `已载入示例图 #${state.sampleIndex}（可反复点）`;
    } catch (e) {
      $('sampleHint').textContent = '示例图片获取失败：' + e.message;
    }
  }
}

/* ---------------- 地理定位 ---------------- */
function bindGeo() {
  $('geoBtn').onclick = () => {
    if (!navigator.geolocation) return ($('siteMsg').textContent = '此浏览器不支持定位');
    $('siteMsg').textContent = '正在定位…';
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const la = pos.coords.latitude, lo = pos.coords.longitude;
        state.lat = la; state.lon = lo; state.siteIndex = -1;
        $('siteMsg').textContent = `已采用定位：${la.toFixed(3)}°N, ${lo.toFixed(3)}°E`;
        renderSites();
      },
      (err) => { $('siteMsg').textContent = '定位失败：' + (err.message || '未授权'); },
      { timeout: 10000, maximumAge: 60000 }
    );
  };
}

/* ---------------- 评估 ---------------- */
function showState(msg, isErr) {
  const el = $('stateMsg');
  el.textContent = msg;
  el.className = 'state-msg' + (isErr ? ' err' : '');
  el.classList.remove('hidden');
}
function hideState() { $('stateMsg').classList.add('hidden'); }

/* ---- 上传前压缩：长边≤1280、JPEG q0.82 —— 识别精度几乎无损，公网传输量降 80%+ ---- */
async function compressImage(file, maxDim = 1280, quality = 0.82) {
  try {
    if (!file || !file.type || !file.type.startsWith('image/')) return file;
    const url = URL.createObjectURL(file);
    try {
      const img = await new Promise((res, rej) => {
        const im = new Image();
        im.onload = () => res(im); im.onerror = rej; im.src = url;
      });
      const longEdge = Math.max(img.naturalWidth, img.naturalHeight);
      const scale = Math.min(1, maxDim / longEdge);
      // 已够小（未缩放且 <1.5MB）就不动，避免二次有损
      if (scale >= 1 && file.size < 1.5 * 1024 * 1024) return file;
      const cv = document.createElement('canvas');
      cv.width = Math.max(1, Math.round(img.naturalWidth * scale));
      cv.height = Math.max(1, Math.round(img.naturalHeight * scale));
      cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
      const blob = await new Promise((res) => cv.toBlob(res, 'image/jpeg', quality));
      if (blob && blob.size < file.size) {
        return new File([blob], (file.name || 'photo.jpg').replace(/\.\w+$/, '') + '_c.jpg', { type: 'image/jpeg' });
      }
    } finally { URL.revokeObjectURL(url); }
  } catch (e) { /* 压缩失败回退原图 */ }
  return file;
}

async function analyze() {
  if (state.busy) return;
  if (!state.file) return showState('请先选择一张珊瑚照片', true);
  state.busy = true;
  $('goBtn').disabled = true;
  $('goBtn').textContent = '识别中…';
  const fd = new FormData();
  const upFile = await compressImage(state.file);
  fd.append('file', upFile, upFile.name || 'photo.jpg');
  // ⚠️ 只有坐标有效时才传：String(null) 会变成字符串 "null"，后端 float 解析失败 → 422
  if (state.lat != null && state.lon != null &&
      Number.isFinite(Number(state.lat)) && Number.isFinite(Number(state.lon))) {
    fd.append('lat', String(state.lat));
    fd.append('lon', String(state.lon));
  }
  if (state.year != null && Number.isFinite(Number(state.year))) {
    fd.append('year', String(state.year));
  }
  if (state.month) fd.append('month', String(state.month));
  if (state.scene) fd.append('scene', state.scene);
  try {
    // 优先走 Agent 研判入口（种级结论 + 气候 + 优先级一次算完），
    // 失败时自动回落到原有 /analyze，保证 APP 永远可用。
    let res = null;
    try {
      const r = await fetch(API + '/agent/v2/analyze/app',
          { method: 'POST', body: fd, headers: Object.assign({}, AUTH_HEADERS) });
      if (r.ok) {
        const j = await r.json();
        if (j && j.success !== false) res = j;
      }
    } catch (e) { /* 回落 */ }
    if (!res) {
      const r = await fetch(API + '/analyze',
          { method: 'POST', body: fd, headers: Object.assign({}, AUTH_HEADERS) });
      if (!r.ok) throw new Error('服务返回 HTTP ' + r.status);
      res = await r.json();
    }
    if (res.success === false) throw new Error(res.error || '评估失败');
    render(res);
    hideState();
    $('results').classList.remove('hidden');
    $('results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) {
    showState('评估失败：' + e.message, true);
  } finally {
    state.busy = false;
    $('goBtn').disabled = false;
    $('goBtn').textContent = '开始评估';
  }
}

/* ---------------- 渲染 ---------------- */
const pct = (v) => (Math.round((Number(v) || 0) * 1000) / 10);

function render(res) {
  // 质量闸门（含拍摄位置）
  const q = res.captureQuality || {};
  const qb = $('qBadge');
  qb.className = 'badge ' + (q.level === 'good' ? 'good' : q.level === 'warn' ? 'warn' : 'bad');
  qb.textContent = { good: '良好', warn: '一般（建议复核）', poor: '不合格' }[q.level] || '未知';
  const qLoc = q.locationText || ((res.site && res.site.name) ? res.site.name : '');
  $('qMsg').textContent = (q.message || '') + (q.usable === false ? '（该图不建议采信）' : '')
    + (qLoc ? `　📍 拍摄位置：${qLoc}` : '');

  // 覆盖率
  const c = res.cover || {};
  const rows = [
    ['活珊瑚', c.alivePct, 'alive'], ['白化珊瑚', c.bleachedPct, 'bleached'],
    ['死亡珊瑚', c.deadPct, 'dead'], ['藻类覆盖', c.algaePct, 'algae'],
    ['沙/碎石/底质', c.substratePct, 'substrate'], ['海草', c.seagrassPct, 'seagrass'],
  ];
  $('coverBars').innerHTML = rows.map(([n, v, k]) => `
    <div class="bar-row">
      <span class="bar-name">${n}</span>
      <div class="bar-track"><div class="bar-fill ${k}" style="width:${Math.min(100, pct(v))}%"></div></div>
      <span class="bar-val">${pct(v)}%</span>
    </div>`).join('');
  $('kpiCoral').textContent = pct(c.coralTotalPct) + '%';
  $('kpiBleachShare').textContent = pct(c.bleachingShareOfCoral) + '%';

  // 白化状态：统一口径优先（与白化分级/优先级/韧性同源），模型原始判读降为参考说明
  const b = res.bleaching || {};
  const uniB = res.unifiedBleach || ((res.agent || {}).unifiedBleach) || {};
  $('bleachLabel').textContent = uniB.level || b.labelCn || '—';
  const conf = pct(b.confidence);
  const sevPct = Math.round((Number(uniB.severity) || 0) * 100);
  $('bleachConf').style.width = Math.min(100, sevPct || conf) + '%';
  $('bleachConfText').textContent = uniB.note
    ? uniB.note + `（模型原始判读：${b.labelCn || '-'} ${conf}%）`
    : `统一严重度 ${sevPct}%　模型：${b.model || '-'}`;
  const box = $('consensusBox');
  const cs = b.consensus;
  if (cs && cs.severity) {
    const cls = cs.severity === 'review' ? 'review' : cs.severity === 'note' ? 'note' : 'agree';
    const icon = cs.severity === 'review' ? '🔍' : cs.severity === 'note' ? 'ℹ️' : '✓';
    box.innerHTML = `<div class="tip ${cls}">${icon} ${cs.reason || ''}
      <div class="muted">第二模型（${b.altModel || '-'}）判定：${b.altLabelCn || '-'} ${pct(b.altConfidence)}%</div></div>`;
    box.classList.remove('hidden');
  } else {
    box.classList.add('hidden');
  }
  // 占比条：优先用统一健康构成（活/部分白化/完全白化/死亡，四项自洽），与分级同源
  const hcAg = res.healthComposition || ((res.agent || {}).healthComposition) || {};
  const comps = hcAg.components || [];
  if (comps.length) {
    $('bleachProbs').innerHTML = comps.map((x) => {
      const share = Math.round((Number(x.share) || 0) * 1000) / 10;
      return `<div class="prob-row"><span>${x.name || x.key}</span>
        <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, share)}%;background:${x.color || '#1E88E5'}"></div></div>
        <span class="bar-val">${share}%</span></div>`;
    }).join('');
  } else {
    const probs = b.probabilities || {};
    $('bleachProbs').innerHTML = Object.keys(probs)
      .sort((x, y) => probs[y] - probs[x])
      .map((k) => {
        const nm = { bleached: '白化', healthy: '健康', dead: '死亡' }[k.toLowerCase()] || k;
        return `<div class="prob-row"><span>${nm}</span>
          <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, pct(probs[k]))}%"></div></div>
          <span class="bar-val">${pct(probs[k])}%</span></div>`;
      }).join('');
  }

  renderVerdict(res);

  // 珊瑚属
  const cr = res.coralRegion || {};
  const top = cr.top || [];
  $('genusTop').textContent = top.length ? top[0].genus : '未识别到珊瑚属';
  // 零样本属级判断可能不返回置信度（null）：此时显示"属级候选"，不要把 null 渲染成 NaN%
  $('genusList').innerHTML = top.map((g) => {
    const c = (g.confidence == null) ? '属级候选' : pct(g.confidence) + '%';
    return `<div class="list-item"><span>${g.genus}</span><span>${c}</span></div>`;
  }).join('');
  // 珊瑚种类（属 → 图鉴具体种类）
  renderSpecies(top, res);

  // 个体计数（真实连通域计数 + 标注框说明）
  const cc = res.coralCount || {};
  $('kpiCount').textContent = cc.count != null ? cc.count : '—';
  $('kpiCountMs').textContent = cc.elapsedMs != null ? Math.round(cc.elapsedMs) + ' ms' : '—';
  const countNote = $('countNote');
  if (countNote) countNote.textContent = cc.note || (cc.available
    ? '珊瑚掩膜距离变换逐株计数：每个峰值框出一株个体，分枝/丛生连片按株径拆分。' : '计数服务暂不可用。');
  // 标注框叠加图：红框=检出的珊瑚个体，黄字=该框株数
  const countImg = $('countOverlay');
  if (countImg) {
    if (cc.overlayUrl) { countImg.src = cc.overlayUrl; countImg.style.display = 'block'; }
    else countImg.style.display = 'none';
  }
  // 口径说明：连片丛生（uncertain）与逐株两种口径文案不同
  const countFoot = document.querySelector('#countCard .muted:last-of-type');
  if (countFoot) countFoot.textContent = cc.uncertain === true
    ? '红框 = 珊瑚丛团块范围（株间边界不可分，株数为按覆盖面积折算的约值）'
    : '红框 = 检出的珊瑚个体（一株一框），黄字 = 序号。';

  // 全图多目标识别（硬/软珊瑚 + 鱼类 + 底栖动物，中文种名）
  renderMultiTargets(res.multiTargets);

  // 环境数据
  const cl = res.climate || {};
  if (cl.ok) {
    $('kpiBaa').textContent = cl.baaLabel || '—';
    $('kpiDhw').textContent = cl.dhwMax != null ? cl.dhwMax : '—';
    $('climateNote').textContent =
      `评估年份 ${cl.year}，最近 NOAA 5km 格点 ${cl.gridCell ? cl.gridCell.lat + '°N ' + cl.gridCell.lon + '°E' : ''}；` +
      `${cl.verdict || ''}${cl.anomalyNote ? '；' + cl.anomalyNote : ''}（来源：${cl.source || 'NOAA'}）`;
  } else {
    $('kpiBaa').textContent = '无数据';
    $('kpiDhw').textContent = '—';
    $('climateNote').textContent = cl.error || '该坐标暂无 NOAA 热应激数据，不给气候结论（不影响图像识别）。';
  }
  if (cl.availableYears && cl.availableYears.length) {
    state.years = cl.availableYears.slice().sort((a, b) => Number(b) - Number(a));
    renderYears();
  }

  // 综合研判
  const r = res.restoration || {};
  const dep = res.deployment || {};
  const sc = [
    ['修复优先级', r.priority], ['恢复潜力', r.recovery && r.recovery.score],
    ['紧迫度', r.urgency && r.urgency.score], ['苗投放适宜度', r.seedlingSuitability],
  ];
  $('restScores').innerHTML = sc.map(([k, v]) =>
    `<div class="score"><div class="score-v">${v != null ? v : '—'}</div><div class="score-k">${k}</div></div>`).join('');
  const adv = (r.deploymentAdvice && r.deploymentAdvice.verdict) || (dep.advice && dep.advice.verdict) ||
    (r.actions && r.actions[0]) || '—';
  $('restAdvice').textContent = `【投放建议】${adv}\n评级：${r.gradeLabel || '—'}` +
    (dep.label ? `\n【历史热压力】${dep.label}；建议避开 ${(dep.avoidMonths || []).join('、')} 月` : '');
  $('reportCn').textContent = r.report || '（无）';
  $('reportEn').textContent = r.reportEn || '（none）';
  // 保存研判结果供中英报告下载
  state.lastRestoration = r;
  state.lastAnalysis = res;                 // 完整识别结果（含 gbAssessment）
  // 供悬浮 AI 问答读取识别上下文（与科普智能问答同源）
  window.__lastAnalysis = res;
  if (res) { res.__lat = state.lat; res.__lon = state.lon; res.__year = state.year; }
  // 只要完成识别就能出报告：无坐标时后端用识别结果 + 国标研判兜底组装
  const canReport = !!(res && res.cover);
  const genBtn = $('genReportBtn');
  if (genBtn) genBtn.disabled = !canReport;
  // Agent v2 分析时已自动生成中英报告 → 直接启用下载，无需再点「生成报告」
  const agentFiles = (res && res.agent && res.agent.report && res.agent.report.files) || null;
  state.reportFiles = agentFiles;
  if (agentFiles) {
    [['dlZhHtml', 'html_zh'], ['dlZhPdf', 'pdf_zh'],
     ['dlEnHtml', 'html_en'], ['dlEnPdf', 'pdf_en']].forEach(([id, key]) => {
      const b = $(id); if (b) b.disabled = !(agentFiles[key] && agentFiles[key].url);
    });
    const n = Object.keys(agentFiles).filter((k) => agentFiles[k] && agentFiles[k].url).length;
    const rmsg0 = $('reportDlMsg');
    if (rmsg0) rmsg0.textContent = `报告已随识别生成（${n} 个文件），点上面按钮直接下载`;
  } else {
    ['dlZhHtml', 'dlZhPdf', 'dlEnHtml', 'dlEnPdf'].forEach((id) => {
      const b = $(id); if (b) b.disabled = true;      // 需先点「生成报告」
    });
    const rmsg = $('reportDlMsg');
    if (rmsg) rmsg.textContent = canReport ? '点「生成报告」后可分别下载中英文 HTML / PDF' : '本次研判无报告内容';
  }

  // 国标研判（GB/T 45025-2024）：先用后端随识别返回的结果渲染，
  // 再带「目标值/基线」重算一次，让逐指标恢复率真正算出来
  renderGbAssessment(res.gbAssessment);
  refreshGbWithReference(res);

  $('disclaimer').textContent = res.disclaimer || '';
  $('meta').textContent = `推理耗时 ${res.inferenceMs != null ? Math.round(res.inferenceMs) + ' ms' : '—'}` +
    `；增强预处理：${res.enhanced ? '开启' : '关闭'}；口径：区域尺度（5km 格点 ≠ 礁点）`;
}

/* 国标研判结果渲染（GB/T 45025-2024） */
/* ---------------- 国标：带目标值/基线重算 ---------------- */
async function refreshGbWithReference(res) {
  try {
    const cover = res.cover || {};
    const tcRaw = $('targetCover') ? Number($('targetCover').value) : NaN;
    const bcRaw = $('baselineCover') ? Number($('baselineCover').value) : NaN;
    // 覆盖率用页面输入；其余指标给通用参考量级（页面已注明"参考值，可改"）
    const target = {
      coralCover: Number.isFinite(tcRaw) ? tcRaw : 60,
      bleachingRate: 10, mortalityRate: 5, macroalgaeCover: 20,
    };
    const baseline = {
      coralCover: Number.isFinite(bcRaw) ? bcRaw : 20,
      bleachingRate: 30, mortalityRate: 15, macroalgaeCover: 25,
    };
    const resp = await fetch(API + '/assess/gb', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, AUTH_HEADERS),
      body: JSON.stringify({
        cover, bleaching: res.bleaching, coralRegion: res.coralRegion,
        climate: res.climate, target, baseline,
      }),
    });
    if (!resp.ok) return;
    const gb = await resp.json();
    if (gb && gb.ok) {
      renderGbAssessment(gb);
      if (state.lastAnalysis) state.lastAnalysis.gbAssessment = gb;   // 报告用带评估的版本
    }
  } catch (e) { /* 失败则保留首次渲染结果，不打断主流程 */ }
}

/* ---------------- 珊瑚种类：属 → 图鉴明细 ---------------- */
let CORAL_CATALOG = null;
async function loadCatalog() {
  if (CORAL_CATALOG) return CORAL_CATALOG;
  try {
    const r = await fetch(API + '/corals?limit=300', { headers: AUTH_HEADERS });
    const j = await r.json();
    const items = j.items || j.corals || (Array.isArray(j) ? j : []);
    CORAL_CATALOG = items;
  } catch (e) {
    CORAL_CATALOG = [];
  }
  return CORAL_CATALOG;
}

/* ---------------- 识别结论卡：一条明确结论 ---------------- */
/* ---- 全图多目标识别卡：彩色框标注图 + 中文摘要 + 逐框中文种名 ---- */
function renderMultiTargets(mt) {
  mt = mt || {};
  const card = $('multiCard');
  if (!card) return;
  const has = Array.isArray(mt.detections) && mt.detections.length > 0;
  $('kpiMultiCount').textContent = has ? mt.detections.length : '—';
  $('kpiMultiMs').textContent = mt.timingMs ? mt.timingMs + ' ms' : '—';
  $('multiSummary').textContent = (mt.summary && mt.summary.text) ||
    (mt.error ? '多目标服务暂不可用：' + mt.error : (mt.detections ? '未检出显著目标' : ''));
  const img = $('multiAnnotated');
  if (mt.annotatedUrl) { img.src = mt.annotatedUrl; img.style.display = 'block'; }
  else img.style.display = 'none';
  const colors = ['#e67e22', '#c7449b', '#2ecc71', '#f1c40f', '#3498db',
    '#1abc9c', '#9b59b6', '#ecf0f1', '#95a5a6', '#d64569'];
  $('multiList').innerHTML = has
    ? mt.detections.slice(0, 12).map((d) => {
        const label = (d.coralType || d.displayName || d.clsName || '目标') +
          (d.speciesCn ? ' · ' + d.speciesCn : (d.speciesName ? ' · ' + d.speciesName : ''));
        const color = colors[(d.clsIdx || 0) % colors.length];
        return `<div style="display:flex;align-items:center;gap:8px">
          <span style="display:inline-block;width:12px;height:12px;border-radius:3px;background:${color};flex:none"></span>
          <span style="flex:1">${label}</span>
          <span class="muted">${pct(d.conf)}%</span></div>`;
      }).join('')
    : '';
}

function renderVerdict(res){
  const sp = (res.species && res.species.top1) ? res.species
           : ((res.agent && res.agent.species) || null);
  const t1 = (sp && sp.top1) || {};
  const cert = (sp && sp.certainty) || ((sp && sp.reliable) ? 'high' : 'medium');
  const confRaw = (t1.displayConfidence != null) ? t1.displayConfidence : t1.confidence;
  const conf = confRaw != null ? Math.round(confRaw * 100) : null;
  const set = (id, txt) => { const e = $(id); if (e) e.textContent = txt; };
  const badge = $('vCert');
  if (badge){
    badge.textContent = cert === 'high' ? '种级结论 · 可直接采用'
                    : cert === 'medium' ? '种级结论 · 建议复核' : '种级结论 · 置信度偏低';
    badge.className = 'verdict-badge' + (cert === 'high' ? '' : cert === 'medium' ? ' warn' : ' bad');
  }
  const ring = $('vRing');
  if (ring) ring.style.setProperty('--p', conf == null ? 0 : conf);
  set('vConf', conf == null ? '—' : conf + '%');
  set('vCn', t1.nameCn || t1.scientificName || '未识别到珊瑚');
  set('vLatin', t1.scientificName || '—');
  const chips = $('vChips');
  if (chips){
    const cs = [];
    if (t1.genus) cs.push('属 ' + t1.genus + (t1.genusCn ? ' · ' + t1.genusCn : ''));
    if (t1.family) cs.push('科 ' + t1.family);
    if (t1.form) cs.push(t1.form);
    if (t1.bleachingRisk) cs.push('白化风险 ' + t1.bleachingRisk);
    if (t1.regionRecords != null) cs.push('南海/珊瑚三角记录 ' + t1.regionRecords);
    if (sp && sp.probeUsed) cs.push('全图鉴探针参与判定');
    chips.innerHTML = cs.map(c => '<span>' + c + '</span>').join('');
  }
  const bl = res.bleaching || {};
  const uni = res.unifiedBleach || ((res.agent || {}).unifiedBleach) || {};
  set('vBleach', uni.level || bl.labelCn || '—');   // 统一白化分级，不再用二分类模型文字
  const clim = res.climate || {};
  const thermal = (res.agent && res.agent.thermal) || {};
  const f = thermal.forecast || {};
  set('vDhw', f.dhwMax != null ? f.dhwMax : (clim.dhwMax != null ? clim.dhwMax : '—'));
  const dk = $('vDhwK'); if (dk) dk.textContent = (f.year || clim.year || '') + ' 年 DHW';
  const rs = (res.agent && res.agent.resilience) || {};
  const rb = $('vRes');
  if (rb){
    rb.textContent = (rs.score != null) ? (rs.score + ' · ' + rs.label) : (f.level || '无点位数据');
    rb.className = rs.label === '高' ? 'good' : rs.label === '中' ? 'warn' : 'bad';
  }
  const pri = res.priority || (res.agent && res.agent.priority) || {};
  const pb = $('vPri');
  if (pb){
    pb.textContent = pri.label ? (pri.label + ' · ' + (pri.score != null ? pri.score + ' 分' : '')) : '—';
    // 修复优先级：越高越需要干预（红=紧急），符合国内色彩习惯
    pb.className = pri.label.indexOf('高') >= 0 ? 'bad' : pri.label.indexOf('中') >= 0 ? 'warn' : 'good';
  }
  const sum = $('vSummary');
  if (sum){
    const bits = [];
    if (t1.nameCn) bits.push('识别为 ' + t1.nameCn + '（' + t1.scientificName + '）');
    if (bl.labelCn) bits.push('白化判读「' + bl.labelCn + '」');
    if (f.available) bits.push(f.year + ' 年 DHW 峰值 ' + f.dhwMax);
    if (pri.label) bits.push('投放优先级「' + pri.label + '」');
    if ((res.agent && res.agent.summary)) bits.push(res.agent.summary);
    sum.textContent = bits.join(' · ');
  }
  const alts = $('vAlts');
  if (alts){
    const rest = ((sp && sp.top5) || []).slice(1, 4);
    alts.innerHTML = rest.length ? ('<div class="label" style="margin:0">其他可能</div>' + rest.map(x => {
      const pcRaw = (x.displayConfidence != null) ? x.displayConfidence : x.confidence;
      const pc = pcRaw != null ? Math.round(pcRaw * 100) : 0;
      return '<div class="v-alt"><div class="n">' + (x.nameCn || x.scientificName) +
        '<i>' + (x.scientificName || '') + '</i></div>' +
        '<div class="t"><i style="width:' + Math.min(pc, 100) + '%"></i></div>' +
        '<div class="p">' + pc + '%</div></div>';
    }).join('')) : '';
  }
}

async function renderSpecies(top, res) {
  const box = $('speciesList');
  if (!box) return;
  // 优先展示 Agent 的种级候选（含置信度），属级只作辅助
  const sp = (res && res.species && res.species.top5 && res.species.top5.length) ? res.species : null;
  if (sp) {
    const cat = await loadCatalog();
    const byLatin = {};
    cat.forEach(c => { byLatin[String(c.latin || '').toLowerCase()] = c; });
    const rows = sp.top5.map((x, i) => {
      const c = byLatin[String(x.scientificName || '').toLowerCase()];
      const pcRaw = (x.displayConfidence != null) ? x.displayConfidence : x.confidence;
      const pc = pcRaw != null ? Math.round(pcRaw * 100) : 0;
      const rank = i === 0 ? '<span class="sp-rank top">判定</span>' : '<span class="sp-rank">候选</span>';
      return `<div class="sp-group">
        <div class="sp-head">${rank}<b>${x.nameCn || x.scientificName}</b>
          <span class="muted">${x.scientificName || ''}</span>
          <span class="muted" style="margin-left:auto">${pc}%</span></div>
        <div class="bar-track" style="margin:4px 0 8px"><div class="bar-fill" style="width:${Math.min(100, pc)}%"></div></div>
        ${c ? `<div class="sp-item">
          <div class="sp-meta">
            ${c.family ? `<span>${c.family}</span>` : ''}
            ${c.genusCn ? `<span>${c.genusCn}</span>` : ''}
            ${c.bleachingRisk ? `<span class="risk-${c.bleachingRisk}">白化风险 ${c.bleachingRisk}</span>` : ''}
            ${c.depthM ? `<span>常见水深 ${c.depthM} m</span>` : ''}
          </div>
          ${c.desc ? `<div class="sp-desc">${c.desc}</div>` : ''}
        </div>` : ''}
      </div>`;
    }).join('');
    box.innerHTML = rows || '<div class="muted">本次未给出种级候选。</div>';
    return;
  }
  if (!top || !top.length) {
    box.innerHTML = '<div class="muted">未识别到珊瑚属，无法关联种类。</div>';
    return;
  }
  box.innerHTML = '<div class="muted">正在关联图鉴…</div>';
  const cat = await loadCatalog();
  if (!cat.length) {
    box.innerHTML = '<div class="muted">图鉴库暂不可用（不影响识别结果）。</div>';
    return;
  }
  const html = top.slice(0, 3).map((g, gi) => {
    const genus = String(g.genus || '');
    const hits = cat.filter((c) => String(c.genus || '').toLowerCase() === genus.toLowerCase());
    const rows = hits.slice(0, 4).map((c) => `
      <div class="sp-item">
        <div class="sp-name">${c.name || '—'} <span class="sp-latin">${c.latin || ''}</span></div>
        <div class="sp-meta">
          ${c.family ? `<span>${c.family}</span>` : ''}
          ${c.bleachingRisk ? `<span class="risk-${c.bleachingRisk}">白化风险 ${c.bleachingRisk}</span>` : ''}
        </div>
        ${c.desc ? `<div class="sp-desc">${c.desc}</div>` : ''}
      </div>`).join('');
    const rank = gi === 0 ? '<span class="sp-rank top">最可能</span>' : '<span class="sp-rank">候选</span>';
    return `<div class="sp-group">
      <div class="sp-head">${rank}<b>${genus}</b>
        <span class="muted">${hits.length ? `图鉴收录 ${hits.length} 种` : '图鉴暂无该属条目'}</span>
      </div>
      ${rows || '<div class="muted" style="font-size:12px">—</div>'}
    </div>`;
  }).join('');
  box.innerHTML = html;
}

function renderGbAssessment(gb) {
  const card = $('gbCard');
  if (!card) return;
  if (!gb) { card.style.display = 'none'; return; }
  card.style.display = '';
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));

  // 角色声明
  if ($('gbRole')) $('gbRole').textContent = gb.roleStatement || '';

  // ① 六步流程
  const wf = gb.workflow || {};
  if ($('gbWorkflow')) {
    const ownerTag = (o) => o === 'human'
      ? '<span style="color:#b0741a">人工·国标</span>'
      : o === 'hybrid' ? '<span style="color:#1a5d9e">AI+人工</span>'
      : '<span style="color:#1a7a4c">AI 自动</span>';
    $('gbWorkflow').innerHTML = (wf.steps || []).map(s =>
      `<div style="padding:6px 0;border-bottom:1px solid #eef3f1">` +
      `<b>${s.no}. ${esc(s.zh)}</b> ${ownerTag(s.owner)}<br>` +
      `<span class="muted">AI：${esc(s.aiRole)}</span><br>` +
      `<span class="muted">产出：${esc(s.output)}</span></div>`).join('') || '（无流程数据）';
  }

  // ② 逐指标评估
  const tla = (gb.threeLevelAssessment || {}).levels || {};
  const ind = tla.indicator || {};
  if ($('gbIndicators')) {
    const items = ind.items || [];
    const rows = items.map(x => {
      const rr = x.recoveryRate;
      const pct = rr != null ? Math.round(rr * 100) : null;
      const bar = pct != null
        ? `<span style="display:inline-block;width:${pct}%;max-width:70px;height:8px;background:#1a5d9e;border-radius:4px;vertical-align:middle"></span> ${pct}%`
        : '<span class="muted">缺目标/基线</span>';
      const src = x.readable_by_ai === 'no'
        ? '<span style="color:#b0741a">须现场</span>'
        : x.readable_by_ai === 'partial' ? '<span style="color:#1a5d9e">属级参考</span>'
        : '<span style="color:#1a7a4c">AI可读</span>';
      return `<div style="padding:4px 0;border-bottom:1px solid #eef3f1">` +
        `<b>${esc(x.zh)}</b> ${src} · 现状 ${x.value != null ? esc(x.value) + (x.unit||'') : '—'}` +
        `<br>${bar} <span class="muted">${esc(x.grade)}</span></div>`;
    }).join('');
    const sum = ind.assessableCount != null
      ? `<div class="muted" style="margin-top:6px">可评估 ${ind.assessableCount}/${ind.totalCount} 项；` +
        `综合恢复率 ${ind.overallRecoveryRate != null ? Math.round(ind.overallRecoveryRate*100)+'%' : '—'}；` +
        `短板：${esc(ind.weakestIndicator || '—')}</div>` : '';
    $('gbIndicators').innerHTML = (rows || '（无指标数据）') + sum;
  }

  // ③ 气候韧性
  const cr = gb.climateResilience || {};
  if ($('gbClimate')) {
    if (cr.available) {
      const levelZh = {severe:'极高胁迫',high:'高胁迫',moderate:'中等胁迫',low:'低胁迫',minimal:'极低胁迫'}[cr.stressLevel] || cr.stressLevel;
      $('gbClimate').innerHTML =
        `<b>胁迫等级：${esc(levelZh)}</b>（评分 ${esc(cr.stressScore)}/100）` +
        ` · 恢复潜力：${esc(cr.recoveryPotential)}<br>` +
        `<span class="muted">DHW ${esc(cr.dhwMax)}℃-周 · ${esc(cr.baaLabel || '')} · ` +
        `DHW≥4 共 ${esc(cr.daysDhwGe4)} 天 · ${esc(cr.verdict || '')}</span><br>` +
        `<span class="muted">${esc(cr.note || '')}</span>`;
    } else {
      $('gbClimate').textContent = cr.note || '无气候数据，韧性维度未纳入（不影响图像识别）。';
    }
  }

  // ④ 修复优先级
  const rp = gb.restorationPriority || {};
  if ($('gbPriority')) {
    const score = rp.score != null ? Math.round(rp.score) : '—';
    $('gbPriority').innerHTML =
      `<b style="color:#b0741a">${esc(rp.label || '—')} · ${score} 分</b>` +
      (rp.climateCoupled ? ' <span class="muted">（已耦合气候胁迫）</span>' : '') +
      `<br><span class="muted">${(rp.reasons || []).map(esc).join('；')}</span>`;
  }

  // ⑤ 伴生生物
  const ba = gb.benthosAssociation || {};
  if ($('gbBenthos')) {
    const items = (ba.items || []).map(it =>
      `<div style="padding:4px 0"><b>${esc(it.zh || it.genus)}（${esc(it.genus)}）</b> · ${esc(it.form)}` +
      `<br><span class="muted">常见伴生：${(it.associated||[]).map(esc).join('、') || '—'}</span>` +
      `<br><span class="muted">${esc(it.note || '')}</span></div>`).join('');
    $('gbBenthos').innerHTML = (items || '（本次未识别到可关联的珊瑚属）') +
      (ba.disclaimer ? `<div class="muted" style="margin-top:6px">${esc(ba.disclaimer)}</div>` : '');
  }
}

/* ---------------- 中英报告下载 ---------------- */
/* 强制下载：fetch → blob → a[download]，不被浏览器弹窗拦截，手机也能直接存文件。
   HTML 版回落到新窗口预览（在线阅读更友好），PDF 一律触发下载。 */
async function downloadFile(url, filename, preview) {
  try {
    const resp = await fetch(url, { headers: Object.assign({}, AUTH_HEADERS) });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const blob = await resp.blob();
    if (preview && String(resp.headers.get('content-type') || '').includes('text/html')) {
      // HTML 报告 → 新窗口在线阅读（同步 open 不被拦截）
      const u = URL.createObjectURL(blob);
      const w = window.open(u, '_blank');
      if (!w) { const a = document.createElement('a'); a.href = u; a.target = '_blank'; a.click(); }
      setTimeout(() => URL.revokeObjectURL(u), 60000);
      return;
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename || decodeURIComponent(String(url.split('/').pop() || 'report'));
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 8000);
  } catch (e) {
    // fetch 失败（如跨域策略）→ 直接打开原始链接兜底
    window.open(url, '_blank');
  }
}

async function downloadReport(kind) {
  const r = state.lastRestoration;
  const msg = $('reportDlMsg');
  if (!r && !state.lastAnalysis) { if (msg) msg.textContent = '请先完成一次识别'; return; }

  // 已生成过且要打开指定文件 → 按类型直接下载/预览
  if (state.reportFiles && kind) {
    const f = state.reportFiles[kind];
    if (f && f.url) {
      downloadFile(f.url, f.file, kind === 'html_zh' || kind === 'html_en');
      return;
    }
  }

  const genBtn = $('genReportBtn');
  if (genBtn) { genBtn.disabled = true; genBtn.textContent = '⏳ 正在生成…'; }
  if (msg) msg.textContent = '生成中，请稍候…';
  try {
    const resp = await fetch(API + '/report/download', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, AUTH_HEADERS),
      body: JSON.stringify({
        siteName: (SITES.find(s => s.lat === state.lat && s.lon === state.lon) || {}).name || '珊瑚礁评估',
        priorityResult: r || {},
        analysis: state.lastAnalysis || null,   // 无坐标时后端据此组装报告
      }),
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const j = await resp.json();
    const f = j.files || {};
    state.reportFiles = f;

    // 启用四个下载按钮（文件不存在的保持禁用）
    [['dlZhHtml', 'html_zh'], ['dlZhPdf', 'pdf_zh'],
     ['dlEnHtml', 'html_en'], ['dlEnPdf', 'pdf_en']].forEach(([btnId, key]) => {
      const b = $(btnId);
      if (b) b.disabled = !(f[key] && f[key].url);
    });

    const has = Object.keys(f).filter(k => f[k] && f[k].url);
    if (!has.length) throw new Error('服务端未返回文件链接');
    if (msg) {
      msg.textContent = '报告已生成：' + has.length + ' 个文件，点上面按钮下载'
        + (j.pdfAvailable === false ? '（PDF 依赖缺失，可浏览器打印为 PDF）' : '');
    }
    // 未指定类型（刚生成）→ 自动打开中文网页版，手机可直接看
    if (!kind && f.html_zh && f.html_zh.url) {
      downloadFile(f.html_zh.url, f.html_zh.file, true);
    }
  } catch (e) {
    if (msg) msg.textContent = '生成失败：' + (e.message || e);
  } finally {
    if (genBtn) { genBtn.disabled = !state.lastAnalysis; genBtn.textContent = '生成报告'; }
  }
}

/* ---------------- Agent 自主研判 ---------------- */
function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const s = String(reader.result || '');
      resolve(s.includes(',') ? s.split(',')[1] : s);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

async function runAgent() {
  const msg = $('agentMsg'), btn = $('agentBtn');
  const answerBox = $('agentAnswer'), traceBox = $('agentTrace');
  if (!state.file) { if (msg) msg.textContent = '请先上传一张珊瑚照片'; return; }
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Agent 调度中…'; }
  if (msg) msg.textContent = 'Agent 正在规划并调用工具，请稍候…';
  if (answerBox) answerBox.textContent = '';
  if (traceBox) traceBox.innerHTML = '';
  try {
    const b64 = await fileToBase64(state.file);
    const question = ($('agentQuestion') && $('agentQuestion').value) || '识别白化、珊瑚种类，按国标评估修复优先级和气候韧性';
    const payload = { image_base64: b64, question };
    if (state.lat != null && state.lon != null) {
      payload.lat = state.lat; payload.lon = state.lon; payload.year = state.year;
    }
    const resp = await fetch(API + '/agent/analyze', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, AUTH_HEADERS),
      body: JSON.stringify(payload),
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const j = await resp.json();
    if (answerBox) answerBox.innerHTML = `<b>🪸 Agent 结论</b><br>${String(j.answer || '').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}`;
    if (traceBox) {
      traceBox.innerHTML = (j.trace || []).map(s =>
        `<div style="padding:6px 0;border-bottom:1px solid #eef3f1">` +
        `<b>[${s.step}] ${String(s.action).replace(/[&<>]/g, '')}</b> ${s.ok ? '✅' : '⚠️'} (${s.ms}ms)<br>` +
        `<span class="muted">💭 ${String(s.thought).replace(/[&<>]/g, '')}</span><br>` +
        `<span class="muted">👁 ${String(s.observation).replace(/[&<>]/g, '')}</span></div>`).join('');
    }
    if ($('agentTools')) $('agentTools').textContent = `调用工具 ${(j.toolsUsed || []).length} 个 · 总耗时 ${j.totalMs}ms`;
    if (msg) msg.textContent = 'Agent 研判完成';
  } catch (e) {
    if (msg) msg.textContent = 'Agent 运行失败：' + (e.message || e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '▶ 运行 Agent'; }
  }
}

/* ---------------- 启动 ---------------- */
window.addEventListener('DOMContentLoaded', () => {
  renderSites(); renderYears(); bindUpload(); bindGeo();
  $('yearSelect').onchange = (e) => setYear(Number(e.target.value), false);
  // 月份 + 场景选择（NOAA 按月查询 + 跨场景识别）
  (function initMonthScene() {
    const ms = $('monthSelect');
    if (ms) {
      ['全年','1月','2月','3月','4月','5月','6月','7月','8月','9月','10月','11月','12月']
        .forEach((label, i) => { const o = document.createElement('option'); o.value = String(i); o.textContent = label; ms.appendChild(o) });
      ms.value = '0';
      ms.onchange = (e) => { state.month = Number(e.target.value); };
    }
    const ss = $('sceneSelect');
    if (ss) ss.onchange = (e) => { state.scene = e.target.value; };
  })();
  $('goBtn').onclick = analyze;
  const genBtn = $('genReportBtn');
  if (genBtn) genBtn.onclick = () => downloadReport();
  [['dlZhHtml', 'html_zh'], ['dlZhPdf', 'pdf_zh'],
   ['dlEnHtml', 'html_en'], ['dlEnPdf', 'pdf_en']].forEach(([id, key]) => {
    const b = $(id);
    if (b) b.onclick = () => downloadReport(state.reportFiles ? key : null);
  });
  const agentBtn = $('agentBtn');
  if (agentBtn) agentBtn.onclick = runAgent;
  $('siteMsg').textContent = SITES.length
    ? `默认：${SITES[0].name}（${SITES[0].lat}°N, ${SITES[0].lon}°E）`
    : '不限海域：上传图片即可识别；填经纬度可叠加气候韧性与国标研判。';
  checkHealth();
  const sitesReady = loadSites();

  // ?auto=1：一键体验（自动取一张真实数据集图片并识别），也用于自动化验证
  const qs = new URLSearchParams(location.search);
  if (qs.get('auto')) {
    setTimeout(async () => {
      try { await sitesReady; await loadSample(); await analyze(); } catch (e) { showState('自动体验失败：' + e.message, true); }
    }, 600);
  }
});
