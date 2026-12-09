/**
 * 蓝珊 · 珊瑚识别 Skill 插件（DSH / Cordis）
 * ================================================================
 * 提供 1 个 Skill + 9 个工具，供蓝珊 Agent 自主调度：
 *
 *   Skill: coral-identification      珊瑚种类识别与白化程度评估
 *   Tool : identify_coral            对一张水下照片做双任务识别
 *   Tool : coral_service_status      查询推理服务与模型状态（只读）
 *   Tool : get_climate_context       气候背景（NOAA 热压力）
 *   Tool : get_deployment_advice     苗种投放时间窗建议
 *   Tool : assess_restoration_priority 修复优先级 + 中英报告
 *   Tool : assess_gb_standard        ★ 国标 GB/T 45025-2024 研判
 *   Tool : export_bilingual_report   ★ 中英报告导出（手机下载）
 *   Tool : run_coral_agent           ★ 触发 ReAct Agent 自主调度全流程
 *
 * 工具能力来自本地/远端推理服务（coral_ml/scripts/serve_fusion.py），
 * 本插件只做"编排 + 调用 + 结果整形"，不含任何模型计算。
 *
 * 服务地址：环境变量 CORAL_API_BASE，默认 http://127.0.0.1:8000
 */
import { readFile } from 'node:fs/promises'
import { basename, extname } from 'node:path'
import { defineTool } from '@deepseek-ai/dsh-tools'

export const name = 'dsh-coral-skill'
export const inject = ['tools', 'skills']

const API_BASE = () => (process.env.CORAL_API_BASE || 'http://127.0.0.1:8000').replace(/\/+$/, '')

/** 把分割结果整理成中文摘要（供模型直接汇报给用户） */
function summarizeCoverage(r) {
  const c = r.cover || {}
  const q = r.captureQuality || {}
  const pct = (v) => `${(Number(v || 0) * 100).toFixed(1)}%`
  const lines = []
  // 拍摄条件不合格时置顶警示——避免用户误信失真的覆盖率
  if (q.usable === false) {
    lines.push('⚠️ 拍摄条件超出模型适用边界，以下覆盖率可能严重失真：')
    lines.push(`   ${q.message || '建议在 10 米以内或加补光灯重拍'}`)
    if (q.contrast != null) lines.push(`   实测对比度 ${q.contrast}（可用阈值 ≥0.030）`)
    lines.push('')
  } else if (q.level === 'warn') {
    lines.push(`💡 ${q.message || '拍摄条件一般，建议开补光灯'}`)
    lines.push('')
  }
  lines.push('【礁区覆盖评估】',
    `  活珊瑚   ${pct(c.alivePct)}`,
    `  白化珊瑚 ${pct(c.bleachedPct)}`,
    `  死亡珊瑚 ${pct(c.deadPct)}`,
    `  藻类覆盖 ${pct(c.algaePct)}`,
    `  沙砾底质 ${pct(c.substratePct)}`,
    `  珊瑚总覆盖 ${pct(c.coralTotalPct)}（占珊瑚的白化比例 ${pct(c.bleachingShareOfCoral)}）`)
  // 白化状态：来自分类模型（分割模型的 bleachedPct 经实测跨域无效，AUC 仅 0.46）
  const bl = r.bleaching
  if (bl) {
    lines.push(`【白化状态·分类模型】${bleachingNote(bl)}`)
    if (bl.reliable === false) lines.push('   ⚠️置信度不足，建议人工复核')
  }
  const tp = (r.topClasses || []).slice(0, 4)
  if (tp.length) {
    lines.push('【主要底栖类别】')
    tp.forEach((t) => lines.push(`  ${t.name}  ${pct(t.pct)}`))
  }
  const cr = r.coralRegion
  if (cr && cr.reliable === false) {
    lines.push(`【珊瑚属识别】置信度不足（${cr.note || '低于门槛'}），本次不给出属级结论`)
  } else if (cr && cr.top && cr.top.length) {
    lines.push('【珊瑚属识别】')
    cr.top.forEach((t) => lines.push(`  ${t.genus}  ${pct(t.confidence)}`))
  }
  lines.push(`（耗时 ${r.inferenceMs ?? '?'} ms）`)
  return lines.join('\n')
}

/** 纯文本渲染助手：canonical value 已经是结构化 JSON，这里只做展示投影。 */
function textRender(fn) {
  return (_args, value) => [{ type: 'text', text: fn(value) }]
}

/** 白化共识/人工复核摘要（双白化模型一致才采信，分歧按置信度分级）。 */
function bleachingNote(bl) {
  if (!bl) return '白化模型未加载'
  const base = `${bl.labelCn || bl.label} ${((Number(bl.confidence) || 0) * 100).toFixed(1)}%`
  const cs = bl.consensus
  if (!cs) return `${base}（单模型，无共识复核）`
  if (cs.severity === 'agree') return `${base}（双模型一致 ✅）`
  if (cs.severity === 'review') return `${base}（⚠️双模型分歧，建议人工复核：${cs.reason || ''}）`
  return `${base}（另一模型持不同意见，仅供参考）`
}

/** 模型后端说明：区分原交付权重与开源替代权重，汇报时如实告知。 */
function backendLine(j) {
  const b = j.modelBackend
  if (b === 'open-weights') {
    return '· 模型来源: 开源替代权重（原交付权重下载源已失效；Coralscapes 分割为同款模型）'
  }
  return `· 模型来源: ${b || 'original 原交付权重'}`
}

const MIME = {
  '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
  '.webp': 'image/webp', '.bmp': 'image/bmp',
}

/**
 * 调用 serve_fusion.py 的 /analyze。
 * lat/lon/year 可选：给了服务端会顺带返回气候背景与修复优先级研判。
 */
async function callAnalyze(imagePath, signal, lat, lon, year, useOrchestration = true) {
  const ext = extname(imagePath).toLowerCase()
  if (!MIME[ext]) throw new Error(`不支持的图片格式 "${ext}"（支持 jpg/jpeg/png/webp/bmp）`)

  let buf
  try {
    buf = await readFile(imagePath)
  } catch (e) {
    throw new Error(`读取图片失败：${imagePath}（${e.code || e.message}）`)
  }
  if (buf.length === 0) throw new Error(`图片为空：${imagePath}`)

  const form = new FormData()
  form.append('file', new Blob([buf], { type: MIME[ext] }), basename(imagePath))

  const qs = new URLSearchParams()
  if (lat != null) qs.set('lat', String(lat))
  if (lon != null) qs.set('lon', String(lon))
  if (year != null) qs.set('year', String(year))
  const suffix = qs.toString() ? `?${qs}` : ''

  // 编排版端点优先（置信度路由 + VLM 二次判读）；服务端为旧版或失败时自动降级 /analyze。
  const endpoints = useOrchestration
    ? [`/analyze_v2${suffix}`, `/analyze${suffix}`]
    : [`/analyze${suffix}`]
  let lastErr = null
  for (const ep of endpoints) {
    let res
    try {
      res = await fetch(`${API_BASE()}${ep}`, { method: 'POST', body: form, signal })
    } catch (e) {
      lastErr = e
      continue
    }
    if (!res.ok) {
      lastErr = new Error(`识别服务返回 ${res.status}：${(await res.text().catch(() => '')).slice(0, 200)}`)
      continue
    }
    return await res.json()
  }
  if (lastErr && lastErr.message && lastErr.message.includes('fetch failed')) {
    throw new Error(
      `无法连接珊瑚识别服务 ${API_BASE()}：${lastErr.message}。` +
      `请先启动：cd coral_ml/scripts && python serve_fusion.py`,
    )
  }
  throw lastErr || new Error('识别服务不可用')
}

// 向后兼容旧名
const callPredict = callAnalyze

/** 推测结果的中文摘要（给模型和用户看的自然语言）。 */
function summarize(r) {
  // 适配 serve_fusion.py /analyze 的返回结构：
  //   cover{覆盖率} + coralRegion{属识别} + bleaching{白化状态}
  const cr = r.coralRegion || {}
  const top = (cr.top && cr.top[0]) || {}
  const bl = r.bleaching || {}
  const c = r.cover || {}
  const q = r.captureQuality || {}
  const pct = (v) => `${(Number(v || 0) * 100).toFixed(1)}%`
  const lines = []
  if (q.usable === false) {
    lines.push('⚠ 拍摄条件超出模型适用边界，以下结果可能严重失真：')
    lines.push(`　　${q.message || '建议在 10 米以内或加补光灯重拍'}`)
  }
  if (cr.reliable === false) {
    lines.push(`【珊瑚属】置信度不足（${cr.note || '低于门槛'}），本次不给出属级结论`)
  } else {
    lines.push(`【珊瑚属】${top.genus || '未知'}  置信度 ${pct(top.confidence)}`)
    const rest = (cr.top || []).slice(1, 3)
    if (rest.length) lines.push('　　其他可能：' + rest.map((t) => `${t.genus} ${pct(t.confidence)}`).join(' / '))
  }
  if (bl.label || bl.labelCn) {
    lines.push(`【白化状态】${bleachingNote(bl)}`)
    if (bl.reliable === false) lines.push('　（置信度不足，建议人工复核）')
  } else {
    lines.push('【白化状态】白化分类模型未加载')
  }
  lines.push(`【覆盖】活珊瑚 ${pct(c.alivePct)}　珊瑚总覆盖 ${pct(c.coralTotalPct)}`)
  if (q.level === 'warn') lines.push(`💡 ${q.message || '拍摄条件一般，建议开补光灯'}`)
  lines.push(`（耗时 ${r.inferenceMs ?? '?'} ms；结果仅供保育决策参考）`)
  return lines.join('\n')
}

export function apply(ctx) {
  /* ---------------- 工具 4：环境数据插件（只读） ---------------- */
  ctx.tools.register(defineTool({
    name: 'get_climate_context',
    description:
      '环境数据插件：查询某个经纬度的海表热压力与白化风险（数据源 NOAA Coral Reef Watch）。'
      + '返回 DHW 峰值、白化预警等级（BAA 0–4）、热浪天数、与其它年份的对比。'
      + '当用户询问「这片海域水温怎么样」「有没有白化风险」「今年热不热」时调用。'
      + '坐标需在 NOAA CRW 数据网格覆盖范围内；不在覆盖范围内时会如实返回「无数据」。',
    parameters: {
      lat: { type: 'number', required: true, description: '纬度，如 4.4' },
      lon: { type: 'number', required: true, description: '经度，如 118.8' },
      year: { type: 'number', required: false, description: '年份（2023/2024/2025），缺省取最新' },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          ok: { type: 'boolean', required: true, description: '查询是否成功' },
          year: { type: 'number', required: true, description: '评估年份' },
          dhwMax: { type: 'number', required: true, description: '年度 DHW 峰值（°C·周）' },
          baaLabel: { type: 'string', required: true, description: '白化预警等级中文名' },
          baa: { type: 'number', required: true, description: 'BAA 等级 0–4' },
          daysDhwGe8: { type: 'number', required: true, description: 'DHW≥8 的天数（严重热应激）' },
          anomalyNote: { type: 'string', required: true, description: '与其它年份的对比说明' },
          verdict: { type: 'string', required: true, description: '热压力解读' },
          summary: { type: 'string', required: true, description: '中文摘要' },
        },
      },
      render: textRender((v) => v.summary),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const base = API_BASE()
      let j
      try {
        const qs = new URLSearchParams({ lat: String(args.lat), lon: String(args.lon) })
        if (args.year) qs.set('year', String(args.year))
        const res = await fetch(`${base}/climate?${qs}`, { signal: exec.signal })
        if (!res.ok) throw new Error(`服务返回 ${res.status}`)
        j = await res.json()
      } catch (e) {
        throw new Error(`无法连接环境数据服务 ${base}：${e.message}。请先启动 serve_fusion.py`)
      }
      if (!j.ok) {
        return { ok: false, year: 0, dhwMax: 0, baaLabel: '无数据', baa: 0,
                 daysDhwGe8: 0, anomalyNote: '', verdict: j.error || '无数据',
                 summary: `查询失败：${j.error || '该坐标无数据'}` }
      }
      const pct = (v) => `${(Number(v || 0) * 100).toFixed(1)}%`
      const lines = [
        `【海表热压力 · ${j.year} 年】`,
        `  格点：${j.gridCell.lat}°N ${j.gridCell.lon}°E（NOAA 5km）`,
        `  DHW 峰值：${j.dhwMax}　白化预警：${j.baaLabel}（${j.baa}/4）`,
        `  热浪天数：DHW≥4 共 ${j.daysDhwGe4} 天，DHW≥8 共 ${j.daysDhwGe8} 天`,
        `  年度对比：${j.anomalyNote}`,
        `  解读：${j.verdict}`,
      ]
      return {
        ok: true, year: j.year, dhwMax: j.dhwMax, baa: j.baa, baaLabel: j.baaLabel,
        daysDhwGe8: j.daysDhwGe8, anomalyNote: j.anomalyNote, verdict: j.verdict,
        summary: lines.join('\n'),
      }
    },
  }))

  /* ---------------- 工具 5：综合研判 + 保育报告 ---------------- */
  ctx.tools.register(defineTool({
    name: 'assess_restoration_priority',
    description:
      '综合研判插件：融合图像研判与 NOAA 环境数据，输出礁区修复优先级、'
      + '珊瑚苗投放适宜度，并自动生成中文保育报告。'
      + '当用户询问「哪里该优先修复」「苗投哪里好」「给我一份保育报告」时调用。'
      + '需要先用 assess_coral_cover 得到覆盖率，再把结果传进来（或用 image_path 一并分析）。',
    parameters: {
      image_path: { type: 'string', required: false,
        description: '本地珊瑚照片绝对路径；给了就自动先做图像研判' },
      alive_pct: { type: 'number', required: false, description: '活珊瑚覆盖率 0–1' },
      bleached_pct: { type: 'number', required: false, description: '白化珊瑚覆盖率 0–1' },
      dead_pct: { type: 'number', required: false, description: '死亡珊瑚覆盖率 0–1' },
      algae_pct: { type: 'number', required: false, description: '藻类覆盖率 0–1' },
      lat: { type: 'number', required: true, description: '纬度（用于查环境数据）' },
      lon: { type: 'number', required: true, description: '经度（用于查环境数据）' },
      year: { type: 'number', required: false, description: '年份，缺省最新' },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          priority: { type: 'number', required: true, description: '修复优先级 0–100' },
          gradeLabel: { type: 'string', required: true, description: '优先级分级中文' },
          seedlingSuitability: { type: 'number', required: true, description: '苗投放适宜度 0–100' },
          recoveryScore: { type: 'number', required: true, description: '恢复潜力 0–100' },
          urgencyScore: { type: 'number', required: true, description: '紧迫度 0–100' },
          topAction: { type: 'string', required: true, description: '首要行动建议' },
          deploymentAdvice: { type: 'string', required: true, description: '投放建议（一句结论 + 三条依据 + 建议避开月份）；无数据时为空串' },
          avoidMonths: { type: 'string', required: true, description: '建议避开投放的月份，如「4、5、6、7 月」；无数据时为空串' },
          report: { type: 'string', required: true, description: '完整中文保育报告' },
          disclaimer: { type: 'string', required: true, description: '定位声明' },
        },
      },
      render: textRender((v) => v.report),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const base = API_BASE()

      // 若给了图片，先做一次图像研判拿到覆盖率
      let cover = null
      if (args.image_path) {
        const a = await callAnalyze(args.image_path, exec.signal, args.lat, args.lon, args.year)
        cover = a.cover
      } else if (args.alive_pct != null) {
        const al = Number(args.alive_pct || 0), bl = Number(args.bleached_pct || 0),
              dd = Number(args.dead_pct || 0)
        cover = { alivePct: al, bleachedPct: bl, deadPct: dd,
                  algaePct: Number(args.algae_pct || 0),
                  coralTotalPct: al + bl + dd }
      }
      if (!cover) throw new Error('需要提供 image_path 或 alive_pct 等覆盖率数值')

      const body = JSON.stringify({ cover, lat: args.lat, lon: args.lon, year: args.year })
      let j
      try {
        const res = await fetch(`${base}/priority`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body, signal: exec.signal,
        })
        if (!res.ok) throw new Error(`服务返回 ${res.status}`)
        j = await res.json()
      } catch (e) {
        throw new Error(`无法连接研判服务 ${base}：${e.message}。请先启动 serve_fusion.py`)
      }
      return {
        priority: Number(j.priority ?? 0),
        gradeLabel: String(j.gradeLabel ?? ''),
        seedlingSuitability: Number(j.seedlingSuitability ?? 0),
        recoveryScore: Number(j.recovery?.score ?? 0),
        urgencyScore: Number(j.urgency?.score ?? 0),
        topAction: String((j.actions || [])[0] ?? ''),
        deploymentAdvice: String(j.deploymentAdvice?.summaryText ?? ''),
        avoidMonths: ((j.deploymentAdvice?.avoidMonths) || []).map((m) => `${m} 月`).join('、'),
        report: String(j.report ?? ''),
        disclaimer: String(j.disclaimer ?? ''),
      }
    },
  }))

  /* ---------------- 工具 6：投放建议（往年白化预警记录） ---------------- */
  ctx.tools.register(defineTool({
    name: 'get_deployment_advice',
    description:
      '**投放建议**：用往年白化预警记录（NOAA CRW DHW/BAA/HotSpot，2023–2025）判断'
      + '某个坐标「适不适合投放珊瑚苗、该避开哪几个月」。返回逐年 DHW 峰值、'
      + '达到白化警戒的年份、风险月份与建议。'
      + '当用户问「这片海适合什么时候投放」「往年什么时候白化严重」「这个点稳不稳」时调用。'
      + '⚠️ 只覆盖**热压力**一个维度（底质/水流/藻类/人力不在内），样本仅 3 年，'
      + '且**不是投放效果评估**。坐标需在 4.025–5.025N × 118.025–119.525E 内，网格外会明确报无数据。',
    parameters: {
      lat: { type: 'number', required: true, description: '纬度，如 4.425' },
      lon: { type: 'number', required: true, description: '经度，如 118.775' },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          ok: { type: 'boolean', required: true, description: '查询是否成功（网格外为 false）' },
          label: { type: 'string', required: true, description: '判定，如「年年达白化警戒」「近 3 年均未达警戒」' },
          alertYears: { type: 'string', required: true, description: '达到警戒的年份' },
          avoidMonths: { type: 'string', required: true, description: '建议避开的月份' },
          safeMonths: { type: 'string', required: true, description: '无风险信号的月份' },
          advice: { type: 'string', required: true, description: '规则化建议（一句话）' },
          summary: { type: 'string', required: true, description: '人类可读的中文摘要' },
        },
      },
      render: textRender((v) => v.summary),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const base = API_BASE()
      let j
      try {
        const qs = new URLSearchParams({ lat: String(args.lat), lon: String(args.lon) })
        const res = await fetch(`${base}/climate/profile?${qs}`, { signal: exec.signal })
        if (!res.ok) throw new Error(`服务返回 ${res.status}`)
        j = await res.json()
      } catch (e) {
        throw new Error(`无法连接投放档案服务 ${base}：${e.message}。请先启动 serve_fusion.py`)
      }
      const monthTxt = (arr) => (arr || []).map((m) => `${m} 月`).join('、') || '无'
      if (!j.ok) {
        return { ok: false, label: '无数据', alertYears: '', avoidMonths: '', safeMonths: '',
                 advice: '', summary: `无法给出投放建议：${j.error || '该坐标无数据'}` }
      }
      const lines = [
        `【投放建议 · 格点 ${j.gridCell.lat}°N ${j.gridCell.lon}°E（NOAA 5km）】`,
        `  判定：${j.label}（达警戒年份：${(j.alertYears || []).join('、') || '无'}）`,
        `  逐年 DHW 峰值：${JSON.stringify(j.peakByYear)}`,
        `  建议避开：${monthTxt(j.avoidMonths)}　无风险月份：${monthTxt(j.safeMonths)}`,
        '',
        j.advice?.text || '',
        '',
        `⚠️ ${j.adviceNote || ''}`,
      ]
      return {
        ok: true,
        label: String(j.label ?? ''),
        alertYears: (j.alertYears || []).join('、'),
        avoidMonths: monthTxt(j.avoidMonths),
        safeMonths: monthTxt(j.safeMonths),
        advice: String(j.advice?.text ?? ''),
        summary: lines.join('\n'),
      }
    },
  }))

  /* ---------------- Skill 注册 ---------------- */
  ctx.skills.register({
    name: 'coral-identification',
    description: '识别水下珊瑚影像的珊瑚属，并评估珊瑚白化状态（健康 / 白化 / 死亡）与覆盖率。',
    whenToUse:
      '当用户上传或指向一张水下珊瑚照片，并询问"这是什么珊瑚""珊瑚白化了吗""健康状态如何"时使用。'
      + '该 Skill 依赖本地评估服务 coral_ml/scripts/serve_fusion.py（默认 http://127.0.0.1:8000）。',
    source: 'runtime',
    invocation: { modelInvocable: true, userInvocable: true },
    content: [
      '# 珊瑚识别（coral-identification）',
      '',
      '## 能做什么',
      '- 珊瑚**属**识别：**34 属**闭集分类（**属级，不是种级**），在分割出的珊瑚主体区域上判定',
      '- 白化程度评估：健康 / 白化 / 死亡 三分类（**整图级**，不是逐个体）；双模型共识，分歧自动降级提示',
      '- 覆盖率评估：活 / 白化 / 死亡 / 藻类 / 底质等百分比（区域尺度）',
      '- 珊瑚**个体计数 + 位置**（P3 附加能力，YOLOv9c 单类检测）',
      '- 环境背景与**投放建议**：NOAA 热压力 + 往年白化预警记录 → 建议避开哪几个月投放',
      '- 以上结果在同一次调用中返回，并附带置信度与"是否需人工复核"标记',
      '',
      '## 模型后端（先用 coral_service_status 确认）',
      '- `modelBackend=original`：原交付权重；白化三分类、属识别为专用训练模型，指标见 README。',
      '- `modelBackend=open-weights`：原权重下载源失效后的开源替代；覆盖率分割是**同款 Coralscapes** 模型；',
      '  白化主模型 Beit 三分类（验证 94.9%）+ NOAA 官方 ViT 共识副模型（测试 85%）+ TTA；',
      '  属级为 BioCLIP 零样本 34 属（**置信度偏低是正常现象**，属级结论仅供参考，必要时人工复核）。',
      '',
      '## 怎么用',
      '1. 先确认用户提供了**本地图片路径**（jpg/png/webp/bmp）。',
      '2. 调用 `identify_coral(image_path=...)`。',
      '3. 把返回的**属名**、白化状态与覆盖率用自然语言汇报；',
      '   **务必同时说明置信度**，并在 `needReview` 为 true 时提示转人工复核。',
      '4. 用户问"有多少株珊瑚"→ 用 `/analyze` 的 `coralCount`（或 `POST /count`）。',
      '5. 用户问"这片海适不适合投放 / 什么时候投"→ 调用 `get_deployment_advice(lat, lon)`，',
      '   或 `assess_restoration_priority` 取其中的 `deploymentAdvice`。',
      '   ⚠️ 该建议**只有热压力一个维度**（样本仅 2023–2025、5km 格点），',
      '   **不是投放效果评估**（项目没有投放后存活率数据）—— 汇报时不要写"效果好"。',
      '',
      '## 调度编排（Agent 一次复杂请求的推荐顺序）',
      '1. `coral_service_status` 先探活并确认 modelBackend / 已加载模型。',
      '2. 有图片 → `identify_coral`（识别+白化+覆盖一次拿全）或 `assess_coral_cover`（只要覆盖率明细）。',
      '3. 需要环境背景 → `get_climate_context(lat, lon)`；问投放时机 → `get_deployment_advice(lat, lon)`。',
      '4. 要最终保育建议 → `assess_restoration_priority`（综合上面结果）。',
      '5. 任一步失败不要臆造结论：先报已知信息，再用状态工具定位，必要时提示人工复核。',
      '',
      '## 汇报口径（重要，属于安全使用边界）',
      '- 数值来自视觉模型测量，不要自行改写或推测百分比。',
      '- 结果仅为保育决策参考，不能作为唯一依据；',
      '- 低置信度 / 双模型分歧 / 拍摄条件越界（`captureUsable=false` / 深度≥15m）必须显式提示人工复核。',
      '- 覆盖率只代表**区域尺度**，站点级不成立；白化是**整图级**结论；气候数据是历史值、非实时。',
      '',
      '## 服务未启动时',
      '提示用户执行：`cd coral_ml/scripts && python serve_fusion.py`，',
      '若 /health 显示模型缺失，执行 `python tools/download_open_weights.py` 取回开源权重；',
      '或用 `coral_service_status` 查看服务与模型状态。',
    ].join('\n'),
  })

  /* ---------------- 工具 1：识别 ---------------- */
  ctx.tools.register(defineTool({
    name: 'identify_coral',
      description:
        '对一张本地水下珊瑚照片同时给出三件事：(1) 珊瑚**属**识别（34 属，'
        + '在分割出的珊瑚主体区域上判定，含置信度）；(2) 白化状态（健康/白化/死亡）；'
        + '(3) 活珊瑚与珊瑚总覆盖百分比。'
        + '当用户上传珊瑚照片并询问「这是什么珊瑚」「白化了吗」「健康状态如何」时调用。'
        + '需要本地图片绝对路径；服务地址由 CORAL_API_BASE 指定（默认 http://127.0.0.1:8000），'
        + '需先启动 coral_ml/scripts/serve_fusion.py。',
      parameters: {
      image_path: {
        type: 'string',
        required: true,
        description: '本地珊瑚照片的绝对路径，支持 .jpg/.jpeg/.png/.webp/.bmp。',
      },
      use_orchestration: {
        type: 'boolean',
        required: false,
        description: '是否启用编排中枢（置信度动态路由 + VLM 二次判读），默认 true；旧服务自动降级。',
      },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          genusName: { type: 'string', required: true, description: '识别出的珊瑚属（拉丁属名）；置信度不足时为空串。' },
          genusConfidence: { type: 'number', required: true, description: '属识别置信度 0–1。' },
          genusReliable: { type: 'boolean', required: true, description: '属识别是否达到置信度门槛。' },
          bleachingLabel: { type: 'string', required: true, description: '白化状态：healthy | bleached | dead。' },
          bleachingLabelCn: { type: 'string', required: true, description: '白化状态中文：健康 | 白化 | 死亡。' },
          bleachingConfidence: { type: 'number', required: true, description: '白化状态置信度 0–1。' },
          bleachingReliable: { type: 'boolean', required: true, description: '白化判定是否达到置信度门槛。' },
          bleachingConsensus: { type: 'object', description: '双白化模型共识状态；单模型时为 null。' },
          captureUsable: { type: 'boolean', required: true, description: '拍摄条件是否在模型适用边界内。' },
          alivePct: { type: 'number', required: true, description: '活珊瑚覆盖百分比 0–1。' },
          coralTotalPct: { type: 'number', required: true, description: '珊瑚总覆盖百分比 0–1。' },
          needReview: { type: 'boolean', required: true, description: '是否建议人工复核（任一项置信度不足）。' },
          orchestrationRoute: { type: 'string', description: '编排路由：accept | vlm_resolved | human_review | reject。' },
          orchestrationTrace: { type: 'string', description: '编排决策轨迹摘要（为什么这么判/由谁仲裁）。' },
          disclaimer: { type: 'string', required: true, description: '使用边界声明。' },
          summary: { type: 'string', required: true, description: '人类可读的中文结论摘要。' },
        },
      },
      render: textRender((v) => v.summary),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const useOrch = args.use_orchestration !== false
      const r = await callPredict(args.image_path, exec.signal, null, null, null, useOrch)
      // /analyze 返回：cover(覆盖率) + coralRegion(属识别) + bleaching(白化状态)
      const cr = r.coralRegion || {}
      const top = (cr.top && cr.top[0]) || {}
      const bl = r.bleaching || {}
      const c = r.cover || {}
      const q = r.captureQuality || {}
      const genusReliable = cr.reliable !== false
      const genus = genusReliable ? (top.genus ?? '') : ''
      // needReview：置信度不足 / 属识别缺失 / 双模型强分歧 / 拍摄条件越界，任一成立即提示人工复核
      const consensusReview = !!(bl.consensus && bl.consensus.review)
      const orchRoute = r.route || null
      const orchEnabled = !!(r.orchestration && r.orchestration.enabled)
      // 编排层一旦明确给出人工复核路由，直接采信（它已综合 VLM 判读结果）
      const needReview = orchEnabled
        ? (orchRoute === 'human_review' || orchRoute === 'reject')
        : (!genusReliable || bl.reliable === false || !genus || consensusReview || q.usable === false)
      const trace = (r.orchestration && r.orchestration.trace) || []
      const traceSummary = trace.length
        ? trace.map((d) => `· ${d.stage}: ${d.reason}`).join('\n')
        : undefined
      return {
        genusName: genus,
        genusConfidence: genusReliable ? Number(top.confidence ?? 0) : 0,
        genusReliable,
        bleachingLabel: bl.label ?? '',
        bleachingLabelCn: bl.labelCn ?? bl.label ?? '',
        bleachingConfidence: Number(bl.confidence ?? 0),
        bleachingReliable: bl.reliable !== false,
        bleachingConsensus: bl.consensus
          ? { agree: !!bl.consensus.agree, severity: bl.consensus.severity || 'unknown',
              review: !!bl.consensus.review, altLabel: bl.altLabelCn || bl.altLabel || '' }
          : null,
        alivePct: Number(c.alivePct ?? 0),
        coralTotalPct: Number(c.coralTotalPct ?? 0),
        captureUsable: q.usable !== false,
        needReview,
        orchestrationRoute: orchRoute || undefined,
        orchestrationTrace: traceSummary,
        disclaimer: r.disclaimer ?? '结果仅供保育决策参考。',
        summary: summarize(r) + `\n【白化复核】${bleachingNote(bl)}`,
      }
    },
  }))

  /* ---------------- 工具 2：服务状态（只读） ---------------- */
  ctx.tools.register(defineTool({
    name: 'coral_service_status',
    description:
      '查询珊瑚识别推理服务的健康状态与已加载模型信息（类别数、测试集准确率、拒识阈值）。'
      + '在识别失败、怀疑服务未启动，或需要向用户说明模型能力边界时调用。只读，不做识别。',
    parameters: {},
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          online: { type: 'boolean', required: true, description: '服务是否在线。' },
          apiBase: { type: 'string', required: true, description: '当前使用的服务地址。' },
          device: { type: 'string', description: '推理设备（cuda/cpu）。' },
          models: { type: 'string', description: '已加载模型与指标的文本摘要。' },
          detail: { type: 'string', description: '错误信息或原始返回。' },
        },
      },
      render: textRender((v) => v.models || v.detail || (v.online ? '服务在线' : '服务离线')),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const base = API_BASE()
      try {
        const res = await fetch(`${base}/health`, { signal: exec.signal })
        if (!res.ok) return { online: false, apiBase: base, detail: `HTTP ${res.status}` }
        const j = await res.json()
        // serve_fusion.py /health: {modelBackend, segmentation, species, segModel,
        //   segCalibrated, categories, bleachAlt, coralCounter}
        const lines = []
        lines.push(backendLine(j))
        lines.push(`· 分割模型: ${j.segModel || '—'}  ${j.segmentation === 'loaded' ? '已加载' : '缺失'}`)
        lines.push(`· 权重校准: ${j.segCalibrated === true ? '✅ 已校准' : '⚠️ 未校准（覆盖率会偏高）'}`)
        lines.push(`· 底栖类别: ${j.categories ?? '—'} 类`)
        lines.push(`· 属分类  : ${j.species === 'loaded' ? '已加载' : '未加载'}`)
        lines.push(`· 白化共识: ${j.bleachAlt && j.bleachAlt !== 'not_loaded' ? `已加载（${j.bleachAlt}）` : '未加载（单模型）'}`)
        lines.push(`· 个体计数: ${j.coralCounter === 'loaded' ? '已加载' : '未加载'}`)
        if (j.modelBackend === 'open-weights') {
          lines.push('· 提示: 开源后端 TTA 已启用，白化判定更稳；属级为 BioCLIP 零样本，置信度偏低属正常。')
        }
        return {
          online: true,
          apiBase: base,
          device: String(j.device ?? ''),
          models: [`服务在线（设备 ${j.device}）`, ...lines].join('\n'),
          detail: JSON.stringify(j),
        }
      } catch (e) {
        return {
          online: false, apiBase: base,
          detail: `无法连接：${e.message}。请先启动 serve_fusion.py`,
        }
      }
    },
  }))

  /* ---------------- 工具 3：礁区覆盖评估（Model A 分割） ---------------- */
  ctx.tools.register(defineTool({
    name: 'assess_coral_cover',
    description:
      '对一张**礁区样方照片**做像素级语义分割，输出活珊瑚/白化珊瑚/死亡珊瑚/藻类覆盖/沙砾底质的'
      + '**百分比**，以及珊瑚总覆盖与白化占比；若属分类模型已就绪，还会给出主要珊瑚属。'
      + '当用户询问"这片礁区覆盖率多少""白化比例多高""珊瑚健康状况如何"，'
      + '或需要对修复点位做量化评估时调用。'
      + '本工具适合**整片礁区/样方**视角的照片；若只想问"这是什么珊瑚"，用 identify_coral。',
    parameters: {
      image_path: {
        type: 'string', required: true,
        description: '本地礁区照片绝对路径，支持 .jpg/.jpeg/.png/.webp。',
      },
      enhance_first: {
        type: 'boolean',
        description: '可选：分割前先做水下色彩还原（15m 以上浑浊水域建议开启）。默认 false。',
      },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          alivePct: { type: 'number', required: true, description: '活珊瑚覆盖百分比（0–1）' },
          bleachedPct: { type: 'number', required: true, description: '白化珊瑚百分比' },
          deadPct: { type: 'number', required: true, description: '死亡珊瑚百分比' },
          algaePct: { type: 'number', required: true, description: '藻类覆盖百分比' },
          substratePct: { type: 'number', required: true, description: '沙/碎石/底质百分比' },
          coralTotalPct: { type: 'number', required: true, description: '珊瑚总覆盖（活+白化+死亡）' },
          bleachingShare: { type: 'number', required: true, description: '白化占珊瑚的比例' },
          topClasses: { type: 'string', required: true, description: '主要底栖类别明细（文本）' },
          dominantGenus: { type: 'string', description: '主要珊瑚属及置信度（若属分类模型已加载且置信度达标）' },
          bleachingState: { type: 'string', required: true, description: '白化状态结论（来自分类模型，含置信度）' },
          captureQuality: { type: 'string', required: true, description: '拍摄条件判定：good/warn/poor 及说明' },
          usable: { type: 'boolean', required: true, description: '照片是否在模型适用边界内（false 时覆盖率不可信）' },
          disclaimer: { type: 'string', required: true, description: '使用边界声明' },
          summary: { type: 'string', required: true, description: '人类可读的中文结论摘要' },
        },
      },
      render: textRender((v) => v.summary),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const ext = extname(args.image_path || '').toLowerCase()
      if (!MIME[ext]) throw new Error(`不支持的图片格式 "${ext}"`)
      let buf
      try {
        buf = await readFile(args.image_path)
      } catch (e) {
        throw new Error(`读取图片失败：${args.image_path}（${e.code || e.message}）`)
      }
      const form = new FormData()
      form.append('file', new Blob([buf], { type: MIME[ext] }), basename(args.image_path))
      const url = `${API_BASE()}/analyze${args.enhance_first ? '?enhance_first=true' : ''}`
      let res
      try {
        res = await fetch(url, { method: 'POST', body: form, signal: exec.signal })
      } catch (e) {
        throw new Error(`无法连接评估服务 ${API_BASE()}：${e.message}。`
          + `请先启动：cd coral_ml/scripts && python serve_fusion.py`)
      }
      if (!res.ok) {
        const t = await res.text().catch(() => '')
        throw new Error(`评估服务返回 ${res.status}：${t.slice(0, 300)}`)
      }
      const r = await res.json()
      const c = r.cover || {}
      const q = r.captureQuality || {}
      const pct = (v) => `${(Number(v || 0) * 100).toFixed(1)}%`
      const tp = (r.topClasses || []).slice(0, 5)
        .map((t) => `${t.name} ${pct(t.pct)}`).join(' / ')
      const dg = r.coralRegion && r.coralRegion.reliable !== false
        && r.coralRegion.top && r.coralRegion.top.length
        ? r.coralRegion.top.map((t) => `${t.genus} ${pct(t.confidence)}`).join(' / ')
        : ''
      return {
        alivePct: Number(c.alivePct ?? 0),
        bleachedPct: Number(c.bleachedPct ?? 0),
        deadPct: Number(c.deadPct ?? 0),
        algaePct: Number(c.algaePct ?? 0),
        substratePct: Number(c.substratePct ?? 0),
        coralTotalPct: Number(c.coralTotalPct ?? 0),
        bleachingShare: Number(c.bleachingShareOfCoral ?? 0),
        topClasses: tp,
        dominantGenus: dg,
        bleachingState: r.bleaching
          ? `${r.bleaching.labelCn || r.bleaching.label} ${pct(r.bleaching.confidence)}`
            + (r.bleaching.reliable === false ? '（置信度不足，建议人工复核）' : '')
          : '未加载白化分类模型',
        captureQuality: `[${q.level || 'unknown'}] ${q.message || ''}`,
        usable: q.usable !== false,
        disclaimer: r.disclaimer ?? '结果仅供保育决策参考。',
        summary: summarizeCoverage(r),
      }
    },
  }));

  /* ---------------- 工具 8：国标研判（GB/T 45025-2024） ---------------- */
  ctx.tools.register(defineTool({
    name: 'assess_gb_standard',
    description:
      '国标研判插件：把 AI 识别结果整理为 GB/T 45025-2024《珊瑚礁生态修复监测和效果评估技术指南》'
      + '的评估指标，执行三级评估（指标级→站位级→修复区级）、气候韧性分析与珊瑚属的伴生底栖生物知识关联。'
      + '重要定位：AI 只代替人眼读图；站位布设、多时相监测、病害与补充量调查等专业步骤仍须按国标人工执行。'
      + '当用户询问「按国标怎么评估」「修复效果如何判定」「这个珊瑚属伴生什么生物」时调用。',
    parameters: {
      cover: { type: 'object', required: true, description: '覆盖率对象 {alivePct, bleachedPct, deadPct, algaePct, coralTotalPct}，可来自 identify_coral。' },
      bleaching: { type: 'object', required: false, description: '白化结果 {label, labelCn, confidence}，可来自 identify_coral。' },
      coral_region: { type: 'object', required: false, description: '珊瑚属识别结果 {reliable, top}，可来自 identify_coral。' },
      target: { type: 'object', required: false, description: '目标值（如 {coralCover: 60}，单位%），来自项目监测方案，AI 不生成。' },
      baseline: { type: 'object', required: false, description: '修复前基线值（如 {coralCover: 20}，单位%）。' },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          standard: { type: 'string', required: true, description: '遵循的国家标准号。' },
          summary: { type: 'string', required: true, description: '国标研判摘要。' },
          effectGrade: { type: 'string', required: true, description: '效果等级。' },
          adaptation: { type: 'string', required: true, description: '适应性管理建议。' },
          benthos: { type: 'string', required: true, description: '珊瑚属的伴生底栖生物知识关联。' },
          disclaimer: { type: 'string', required: true, description: '能力边界声明。' },
        },
      },
      render: textRender((v) => v.summary),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const body = {
        cover: args.cover || {},
        bleaching: args.bleaching || null,
        coralRegion: args.coral_region || null,
        target: args.target || null,
        baseline: args.baseline || null,
      }
      let j
      try {
        const res = await fetch(`${API_BASE()}/assess/gb`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body), signal: exec.signal,
        })
        if (!res.ok) throw new Error(`服务返回 ${res.status}`)
        j = await res.json()
      } catch (e) {
        throw new Error(`无法连接国标研判服务 ${API_BASE()}：${e.message}。请先启动 serve_fusion.py`)
      }
      const ta = j.threeLevelAssessment || {}
      const eff = ta.effectGrade || {}
      const obs = (j.indicators || {}).observations || {}
      const benthos = (j.benthosAssociation || {}).items || []
      const benthosTxt = benthos.length
        ? benthos.map((b) => `${b.genus}（${b.zh || b.form}）→ ${(b.associated || []).join('、')}`).join('；')
        : '未识别到可关联的珊瑚属'
      const lines = [
        `【国标研判 · ${j.standard || 'GB/T 45025-2024'}】`,
        `  珊瑚覆盖率：${obs.coralCover ? obs.coralCover.value : '—'}%　白化率：${obs.bleachingRate ? obs.bleachingRate.value : '—'}%`,
        `  修复效果等级：${eff.zh || '不可评估'}`,
        `  适应性建议：${(ta.adaptation || {}).zh || '补充目标值与修复前基线后复评'}`,
        `  气候韧性：${(j.climateResilience || {}).resilienceHint || 'unknown'}`,
        `  伴生底栖生物（知识关联，非识别）：${benthosTxt}`,
      ]
      return {
        standard: j.standard || 'GB/T 45025-2024',
        summary: lines.join('\n'),
        effectGrade: eff.zh || '不可评估',
        adaptation: (ta.adaptation || {}).zh || '补充目标值与修复前基线后复评',
        benthos: benthosTxt,
        disclaimer: j.roleStatement || 'AI 仅代替人眼读图，专业步骤按国标人工执行。',
      }
    },
  }));

  /* ---------------- 工具 9：导出中英报告（手机下载） ---------------- */
  ctx.tools.register(defineTool({
    name: 'export_bilingual_report',
    description:
      '把研判结果导出为中英文双语报告，生成 PDF + 自包含 HTML 两种格式，返回手机可直接下载的链接。'
      + '在用户说「导出报告」「下载中英文报告」「生成报告给我」时调用。'
      + '输入 priorityResult 通常是 assess_restoration_priority 或 assess_gb_standard 的结果。',
    parameters: {
      priority_result: { type: 'object', required: true, description: '研判结果对象（含 report/reportEn 等字段）。' },
      site_name: { type: 'string', required: false, description: '礁区名称，用于报告标题与文件名。' },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          ok: { type: 'boolean', required: true, description: '是否生成成功。' },
          summary: { type: 'string', required: true, description: '下载链接说明。' },
        },
      },
      render: textRender((v) => v.summary),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      const body = { siteName: args.site_name || '珊瑚礁评估', priorityResult: args.priority_result || {} }
      let j
      try {
        const res = await fetch(`${API_BASE()}/report/download`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body), signal: exec.signal,
        })
        if (!res.ok) throw new Error(`服务返回 ${res.status}`)
        j = await res.json()
      } catch (e) {
        throw new Error(`无法连接报告服务 ${API_BASE()}：${e.message}。请先启动 serve_fusion.py`)
      }
      const f = j.files || {}
      const item = (k) => f[k] && f[k].url ? `${k}: ${API_BASE()}${f[k].url}` : `${k}: 不可用`
      const lines = [
        '【中英文报告已生成】手机浏览器打开以下链接即可下载/查看：',
        `  中文 HTML: ${item('html_zh')}`,
        `  英文 HTML: ${item('html_en')}`,
        `  中文 PDF : ${item('pdf_zh')}`,
        `  英文 PDF : ${item('pdf_en')}`,
        j.pdfAvailable ? '' : '  （PDF 库未安装，当前只提供 HTML；HTML 可在手机浏览器打印为 PDF）',
      ].filter(Boolean)
      return { ok: !!j.ok, summary: lines.join('\n') }
    },
  }))

  /* ---------------- 工具 10：触发 ReAct Agent 自主调度 ---------------- */
  ctx.tools.register(defineTool({
    name: 'run_coral_agent',
    description:
      '启动 ReAct 式珊瑚礁研判 Agent：自主规划并依次调用质量闸门、覆盖率分割、白化判别、'
      + '属种识别、国标 GB/T 45025-2024 研判、NOAA 气候韧性、修复优先级等工具，全程留痕。'
      + '当用户说「用 Agent 分析这张图」「自主研判」「完整评估这张珊瑚照片」时调用。'
      + '输入本地图片路径（Agent 会读取为 base64），可选经纬度以叠加气候韧性。',
    parameters: {
      image_path: { type: 'string', required: true, description: '本地珊瑚照片路径（jpg/png）。' },
      question: { type: 'string', required: false, description: '给 Agent 的问题，缺省为完整研判。' },
      lat: { type: 'number', required: false, description: '纬度，用于叠加气候韧性。' },
      lon: { type: 'number', required: false, description: '经度，用于叠加气候韧性。' },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: {
          ok: { type: 'boolean', required: true, description: 'Agent 是否执行成功。' },
          summary: { type: 'string', required: true, description: 'Agent 结论 + 执行轨迹摘要。' },
        },
      },
      render: textRender((v) => v.summary),
    },
    execute: async (args, exec) => {
      exec.signal.throwIfAborted()
      let b64
      try {
        const buf = await readFile(args.image_path)
        b64 = buf.toString('base64')
      } catch (e) {
        throw new Error(`读取图片失败 ${args.image_path}：${e.message}`)
      }
      const body = {
        image_base64: b64,
        question: args.question || '识别白化、珊瑚种类，按国标评估修复优先级和气候韧性',
      }
      if (args.lat != null && args.lon != null) { body.lat = args.lat; body.lon = args.lon }
      let j
      try {
        const res = await fetch(`${API_BASE()}/agent/analyze`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body), signal: exec.signal,
        })
        if (!res.ok) throw new Error(`服务返回 ${res.status}`)
        j = await res.json()
      } catch (e) {
        throw new Error(`无法连接 Agent 服务 ${API_BASE()}：${e.message}。请先启动 serve_fusion.py`)
      }
      const lines = [
        '【Agent 研判结论】',
        `  ${j.answer || '（无结论）'}`,
        `  调用工具 ${(j.toolsUsed || []).length} 个 · 耗时 ${j.totalMs}ms`,
        '  执行轨迹：',
        ...(j.trace || []).map(s => `    [${s.step}] ${s.action}: ${s.observation}`),
      ]
      return { ok: !!j.ok, summary: lines.join('\n') }
    },
  }))
}
