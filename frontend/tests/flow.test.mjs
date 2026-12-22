import test from 'node:test'
import assert from 'node:assert/strict'
import { checkFlow, stagesFor, flowFromText } from '../src/flow.js'
import { orderedReplies, link } from '../src/supervision.js'
import { liveLabel, oneLine } from '../src/presentation.js'

const people = ['产品经理', '研发', '测试', '设计'].map((name, i) => ({
  name,
  id: i + 1,
  role: name,
}))
const chain = {
  mode: 'workflow',
  people,
  workers: [2, 3, 4],
  rules: [link(1, 2)],
  dependencies: [{ before: 2, after: 3 }],
}
const event = (step, member, status, id, props = {}) => ({
  step,
  member,
  status,
  id,
  batch: 'x',
  ...props,
})

test('IDs, duplicates and cycles checked even when supervisors also execute', () => {
  assert.equal(checkFlow(people, chain), '')
  for (const deps of [
    [{ before: 3, after: 3 }],
    [{ before: 99, after: 4 }],
    [...chain.dependencies, ...chain.dependencies],
    [...chain.dependencies, { before: 3, after: 4 }, { before: 4, after: 2 }],
  ]) {
    assert.ok(checkFlow(people, { ...chain, dependencies: deps }))
  }
  assert.ok(checkFlow(people.slice(1), chain))
  assert.ok(checkFlow(people, { ...chain, rules: [link(2, 2)] }))
  assert.ok(
    checkFlow(
      Array.from({ length: 11 }, (_, i) => ({ id: i + 1 })),
      chain,
    ),
  )
})

test('a draft can suggest exact names, never silently infer missing members or expand permissions', () => {
  const draft = flowFromText(people, '产品经理监督研发，研发完成后，测试开始验收。')
  assert.deepEqual(draft.rules, [link(1, 2)])
  assert.deepEqual(draft.dependencies, chain.dependencies)
  assert.deepEqual(flowFromText(people, '请不要让产品经理监督研发，其他人自行安排。'), {
    rules: [],
    dependencies: [],
  })
  assert.deepEqual(
    flowFromText(people, '由 @产品经理 监督 @研发，@研发 做完后 @测试 开始工作。'),
    draft,
  )
})

test('shows initial chain before any token, waits through correction and tracks independent delivery', () => {
  const rows = []
  const state = () => stagesFor(chain, rows, true).flatMap((s) => s.nodes)
  const worker = (name) => state().find((n) => n.name === name && n.kind === 'work')
  assert.deepEqual(
    state().map((n) => n.name),
    ['总指挥', '产品经理', '研发', '设计', '测试', '总指挥'],
  )
  assert.match(worker('研发').reviewers, /产品经理/)
  assert.match(worker('测试').predecessors, /研发/)
  assert.match(worker('测试').label, /等待/)
  rows.push(
    event(8, null, 'done', 1),
    event(4, 1, 'done', 2),
    event(5, 2, 'running', 3),
    event(5, 4, 'done', 4),
    event(7, 1, 'running', 5, { steps: [{ source: 3, target: 2 }] }),
  )
  assert.match(worker('研发').label, /核对/)
  assert.equal(worker('设计').label, '已完成')
  rows[4].status = 'done'
  rows[2].status = 'stopped'
  rows.push(event(6, 2, 'running', 6))
  assert.match(worker('研发').label, /纠偏/)
  assert.equal(worker('研发').id, 6)
  rows[5].status = 'done'
  rows.push(event(5, 3, 'running', 7, { steps: [{ status: 'running', browser_request: 'yes' }] }))
  assert.match(worker('测试').label, /确认/)
  assert.match(liveLabel(rows[6], 0), /确认/)
  assert.equal(
    oneLine(
      { step: 1, status: 'done', content: 'ok', steps: [{ shot: 'img', status: 'done' }] },
      true,
      true,
    ),
    false,
  )
})

test('closed batches have no phantom pending rows, native temporary members and repeated review are distinct', () => {
  const chain = {
    people: [
      { id: null, name: '方案专家' },
      { id: null, name: '执行专家' },
    ],
    workers: [null, null],
    dependencies: [],
    rules: [],
    mode: 'native',
  }
  const rows = [
    event(1, null, 'failed', 1, { name: '总指挥', role: '原生蜂群' }),
    event(1, null, 'done', 2, { name: '执行专家' }),
  ]
  const nodes = stagesFor(chain, rows, false).flatMap((s) => s.nodes)
  assert.deepEqual(
    nodes.map((n) => n.id),
    [1, undefined, 2],
  )
  assert.equal(nodes[1].label, '未启动')
  assert.equal(stagesFor({ ...chain, people, mode: 'review' }, [], true).length, 3)
})

test('keep summary after delivered work and preserve retry order', () => {
  const work = [
    event(0, null, 'done', 1),
    event(8, null, 'done', 2),
    event(5, 2, 'done', 3),
    event(3, null, 'done', 4),
  ]
  assert.deepEqual(orderedReplies(work), work)
  const rows = [event(1, 2, 'failed', 1), event(1, 2, 'running', 2)]
  const nodes = stagesFor({ ...chain, mode: 'parallel', people: [people[1]] }, rows, true)[0].nodes
  assert.equal(nodes.length, 1)
  assert.equal(nodes[0].id, 2)
})
