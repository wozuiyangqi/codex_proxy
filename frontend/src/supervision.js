import { resolveAudience, supervisionPair } from './audience.js'

/** @typedef {import('./types').Rule} Rule */
/** @typedef {import('./types').Member} Member */
/** @typedef {import('./types').Message} Message */

/** @returns {Rule} */
export function link(supervisor, executor, focus = '') {
  return {
    supervisor,
    executor,
    stages: ['progress', 'write', 'test', 'final'],
    policy: 'block',
    focus,
    code: false,
  }
}
export function canRead(member) {
  return ['read', 'propose', 'auto', 'develop'].includes(member?.access)
}

/** @returns {Rule[]} */
export function initialGraph(members, saved, oldPair, selection = []) {
  if (saved.revision) return saved.rules
  const [source, target] = supervisionPair(members, oldPair, selection)
  return source && target ? [link(source, target)] : []
}

function unique(members, pattern) {
  const matches = members.filter((m) => pattern.test(m.role))
  return matches.length === 1 ? matches[0] : null
}

/** @param {Member[]} members @returns {Rule[]} */
export function graphPreset(kind, members, selected) {
  if (kind === 'many') {
    if (!members.some((m) => m.id === selected) || members.length > 10) return []
    return members.filter((m) => m.id !== selected).map((m) => link(selected, m.id))
  }
  const pm = unique(members, /产品经理|产品负责人|产品总监/)
  const dedicated = members.filter((m) =>
    /^(测试工程师|测试|质量工程师|质量负责人|QA)$/i.test(m.role),
  )
  const qa = unique(dedicated.length ? dedicated : members, /测试|质量工程师|质量负责人|QA/i)
  const front = unique(members, /前端/)
  const back = unique(members, /后端/)
  if (!pm || !qa || !front || !back || new Set([pm, qa, front, back]).size < 4) return []
  const workers = [front, back]
  const product = workers.map((w) =>
    link(pm.id, w.id, '核对需求范围、用户流程与验收条件，发现偏离及时纠正。'),
  )
  const quality = workers.map((w) => {
    const edge = link(qa.id, w.id, '检查实际变更、边界条件和测试结果，不凭摘要推断代码质量。')
    edge.stages = ['write', 'test', 'final']
    edge.code = canRead(qa)
    return edge
  })
  const rules = [...product, ...quality]
  if (kind === 'mutual') {
    for (const [a, b] of [
      [front, back],
      [back, front],
    ]) {
      const edge = link(a.id, b.id, '核对接口字段、错误码与前后端约定。')
      edge.stages = ['write', 'final']
      edge.policy = 'notify'
      rules.push(edge)
    }
  }
  return rules
}

export function cellLabel(edge) {
  if (!edge) return '关闭'
  if (edge.policy === 'notify') return '提醒'
  if (edge.policy === 'confirm') return '裁决'
  if (edge.code && edge.stages.includes('write')) return '代码'
  if (edge.stages.includes('progress')) return '逐段'
  return edge.stages.length === 1
    ? { write: '操作', test: '测试', final: '交付' }[edge.stages[0]] || '设置'
    : '自定'
}

export function graphSummary(rules) {
  const leads = new Set(rules.map((r) => r.supervisor))
  const targets = new Set(rules.map((r) => r.executor))
  return {
    reviewers: leads.size,
    workers: targets.size,
    people: new Set([...leads, ...targets]).size,
  }
}
export function roleFor(id, rules) {
  const lead = rules.some((r) => r.supervisor === id)
  const target = rules.some((r) => r.executor === id)
  return lead && target ? '监督兼执行' : lead ? '监督人' : target ? '执行人' : ''
}

/** @param {Member[]} members @param {Rule[]} rules */
export function graphAudience(members, rules, text, needsReview = false) {
  const issue = (problem) => ({ ids: [], problem, all: false, namedAll: false })
  if (needsReview) return issue('群成员已变更，请核对并保存监督关系')
  if (members.length < 2) return issue('请先添加至少两位群成员')
  if (!rules.length) return issue('请设置至少一条监督关系')
  const seen = new Set()
  const involved = new Set()
  for (const r of rules) {
    const key = r.supervisor + '-' + r.executor
    const lead = members.find((m) => m.id === r.supervisor)
    if (
      !lead ||
      r.supervisor === r.executor ||
      !members.some((m) => m.id === r.executor) ||
      seen.has(key)
    )
      return issue('成员或监督关系已变化，请重新设置')
    if (!r.stages.length) return issue('请选择检查时机')
    if (r.code && !canRead(lead)) return issue(lead.name + ' 没有项目读取权限，请调整代码审查')
    if (r.code && !r.stages.includes('write')) return issue('查看代码差异需要开启操作前检查')
    seen.add(key)
    involved.add(r.supervisor)
    involved.add(r.executor)
  }
  if (involved.size > 10) return issue('每轮最多 10 位参与成员，请减少关系')
  const ids = members.filter((m) => involved.has(m.id)).map((m) => m.id)
  const parsed = resolveAudience(members, ids, text)
  if (parsed.problem || parsed.ids.length !== ids.length)
    return issue('只能点名本轮监督关系中的成员')
  return parsed
}

/** @param {Message[]} rows @returns {Message[]} */
export function orderedReplies(rows) {
  const result = []
  const planned = new Set(
    rows.filter((m) => m.step === 8 || m.report?.chain?.mode === 'workflow').map((m) => m.batch),
  )
  let batch = ''
  let deliveries = []
  for (const m of rows) {
    if (batch !== m.batch) {
      result.push(...deliveries)
      deliveries = []
      batch = m.batch
    }
    if (
      (m.model === 'Maven' && m.role === '无人值守验收') ||
      (m.step && m.role === '原生蜂群' && !m.member) ||
      (!planned.has(m.batch) && [5, 6].includes(m.step) && m.status === 'done')
    )
      deliveries.push(m)
    else result.push(m)
  }
  return [...result, ...deliveries]
}

/** @param {Message[]} rows @returns {Map<string, number[]>} */
export function passedChecks(rows) {
  const batches = new Map()
  for (const m of rows) {
    if (m.step !== 7 || m.status !== 'done' || m.steps?.[0]?.decision !== 'pass') continue
    if (!batches.has(m.batch)) batches.set(m.batch, [])
    batches.get(m.batch).push(m.id)
  }
  for (const [key, ids] of batches) if (ids.length < 4) batches.delete(key)
  return batches
}
