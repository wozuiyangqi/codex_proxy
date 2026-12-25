import { link, graphAudience } from './supervision.js'
import { liveAction } from './presentation.js'

/** @typedef {import('./types').Flow} Flow */
/** @typedef {import('./types').Chain} Chain */
/** @typedef {import('./types').Message} Message */

/** @param {import('./types').Member[]} people @param {Flow} flow */
export function checkFlow(people, flow) {
  if (!people.length) return '请先选择成员'
  if (people.length > 10) return '任务编排最多选择 10 位成员'
  if (flow.rules.length) {
    const issue = graphAudience(people, flow.rules, '').problem
    if (issue) return issue
  }
  const waiting = new Map(people.map((p) => [p.id, new Set()]))
  for (const { before, after } of flow.dependencies) {
    if (!waiting.has(before) || !waiting.has(after)) return '成员已变化，请重新设置交接'
    if (before === after) return '交接前后需要两位不同的成员'
    if (waiting.get(after).has(before)) return '这条交接已存在'
    waiting.get(after).add(before)
  }
  while (waiting.size) {
    const next = [...waiting].find(([, deps]) => !deps.size)
    if (!next) return '交接顺序存在循环，请调整前后关系'
    waiting.delete(next[0])
    for (const deps of waiting.values()) deps.delete(next[0])
  }
  return ''
}

// Exact-name proposals are only used after the user explicitly applies them in the editor.
/** @returns {Flow} */
export function flowFromText(people, text) {
  const ids = new Map(people.map((p) => [p.name, p.id]))
  const rules = [],
    dependencies = []
  if (!ids.size) return { rules, dependencies }
  const names = [...ids.keys()]
    .sort((a, b) => b.length - a.length)
    .map((n) => n.replace(/[.*+?^$}{()|[\]\\]/g, '\\$&'))
    .join('|')
  const p = '@?(' + names + ')\\s*'
  const oversight = new RegExp(
    '^(?:由|让|请)?\\s*' + p + '(?:负责)?(?:监督|督导|审查)\\s*' + p + '(?=$|[，、,\\s])',
  )
  const handoff = new RegExp(
    '^(?:等|待|由|让|请)?\\s*' +
      p +
      '(?:完成|做完|交付|结束)(?:之后|后)\\s*[，,]?\\s*(?:再由|由|再让|让)?\\s*' +
      p +
      '(?:再)?(?:开始|继续|接手|接力|执行|负责)',
  )
  for (const clause of text.split(/[。\n；;!?！？]/)) {
    for (const part of clause.split(/[，,]/)) {
      const rule = part.trim().match(oversight)
      if (rule) rules.push(link(ids.get(rule[1]), ids.get(rule[2])))
    }
    const pieces = clause.split(/[，,]/)
    for (const [index, chunk] of pieces.entries()) {
      const part = chunk + ',' + (pieces[index + 1] || '')
      const dep = part.trim().match(handoff)
      if (dep) dependencies.push({ before: ids.get(dep[1]), after: ids.get(dep[2]) })
    }
  }
  return { rules, dependencies }
}

const labels = {
  done: '已完成',
  queued: '排队中',
  running: '执行中',
  stopped: '已停止',
  interrupted: '已中断',
  failed: '失败',
  skipped: '已跳过',
}

/** @param {Chain} chain @param {Message[]} rows @param {boolean} active */
export function stagesFor(chain, rows, active) {
  const { mode, people, workers, rules, dependencies } = chain
  const leader = { name: '总指挥', id: null }
  const latest = mode === 'maven' ? rows : [...rows].reverse()
  const names = (ids) =>
    people
      .filter((p) => ids.includes(p.id))
      .map((p) => p.name)
      .join('、')
  const node = (person, steps, kind = 'work') => {
    const row = latest.find(
      (r) =>
        steps.includes(r.step) &&
        (person.id === null ? r.name === person.name : r.member === person.id),
    )
    const id = person.id
    const incoming = kind === 'work' ? rules.filter((r) => r.executor === id) : []
    const reviewers = names(incoming.map((r) => r.supervisor))
    const predecessors =
      kind === 'work' ? names(dependencies.filter((d) => d.after === id).map((d) => d.before)) : ''
    const targets =
      kind === 'lead' ? names(rules.filter((r) => r.supervisor === id).map((r) => r.executor)) : ''
    const checks =
      kind === 'work' && row
        ? rows.filter((r) => r.step === 7 && r.steps?.[0]?.source === row.id)
        : []
    const state = row?.status || (active ? 'waiting' : 'skipped')
    let label = row
      ? labels[state]
      : active
        ? predecessors
          ? '等待交接'
          : reviewers
            ? '等待方向'
            : '等待中'
        : '未启动'
    const running = liveAction(row?.steps)
    if (state === 'running') {
      if (mode === 'maven' && row.detail) label = row.detail
      else if (running?.awaiting_screen) label = '等待窗口操作确认'
      else if (running?.command_request)
        label =
          running.operation === 'ssh'
            ? '等待 SSH 审批'
            : running.operation === 'shell'
              ? '等待命令审批'
              : '等待数据库审批'
      else if (running?.browser_request) label = running.handoff === 'active' ? '接管中' : '等待确认'
      else if (checks.some((c) => c.status === 'running')) label = '监督核对中'
      else if (running) label = running.title
      else if (row.step === 6) label = '纠偏执行中'
      else if (row.step === 8) label = mode === 'auto' ? '正在匹配成员' : '分工中'
      else if (row.step === 4) label = '定方向'
      else if (row.step === 3) label = '汇总中'
      else if (row.chunks) label = '回复中'
    }
    return {
      name: person.name,
      id: row?.id,
      kind,
      label,
      state,
      reviewers,
      predecessors,
      targets,
      checks: checks.length,
      correction: row?.step === 6,
      primary: kind === 'work' && id === chain.primary,
      pending: !!(running?.browser_request || running?.command_request || running?.awaiting_screen),
      screen: !!running?.awaiting_screen,
      command: !!running?.command_request,
    }
  }
  const stages = []
  function stage(title, nodes) {
    if (nodes.length) stages.push({ title, nodes })
  }
  if (mode === 'workflow') stage('分派', [node(leader, [8], 'leader')])
  if (mode === 'auto') stage('选人', [node(leader, [8], 'leader')])
  if (mode === 'native') stage('派生与汇总', [node(leader, [1], 'leader')])
  if (mode === 'workflow' || mode === 'supervise' || mode === 'auto') {
    stage(
      '监督',
      people
        .filter((p) => rules.some((r) => r.supervisor === p.id))
        .map((p) => node(p, [4], 'lead')),
    )
    let remaining = people.filter((p) => workers.includes(p.id))
    while (remaining.length) {
      const group = remaining.filter(
        (p) =>
          !dependencies.some((d) => d.after === p.id && remaining.some((w) => w.id === d.before)),
      )
      if (!group.length) break
      stage(
        group.some((p) => dependencies.some((d) => d.after === p.id)) ? '交接' : '执行',
        group.map((p) => node(p, [5, 6])),
      )
      remaining = remaining.filter((p) => !group.includes(p))
    }
  } else {
    const review = mode === 'review' || mode === 'debate'
    stage(
      mode === 'maven' ? '逐模块验收' : review ? '首轮' : '并行',
      people.map((p) => node(p, [1])),
    )
    if (review)
      stage(
        '复议',
        people.map((p) => node(p, [2], 'review')),
      )
  }
  if (['review', 'debate', 'workflow'].includes(mode)) stage('汇总', [node(leader, [3], 'leader')])
  return stages
}
