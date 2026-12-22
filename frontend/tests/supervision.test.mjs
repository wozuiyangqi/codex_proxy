import test from 'node:test'
import assert from 'node:assert/strict'
import {
  link,
  graphAudience,
  graphPreset,
  graphSummary,
  roleFor,
  cellLabel,
  initialGraph,
  orderedReplies,
} from '../src/supervision.js'

const roster = ['产品经理', '测试工程师', '前端工程师', '后端工程师', '设计师'].map((role, i) => ({
  id: i + 1,
  name: role.slice(0, 2),
  role,
  access: i === 1 ? 'read' : 'none',
}))
const preset = () => graphPreset('dual', roster, 1)
test('产品、测试双审按角色选择前后端，代码差异需要当前读取权限', () => {
  const rules = preset()
  assert.deepEqual(
    rules.map((r) => [r.supervisor, r.executor]),
    [
      [1, 3],
      [1, 4],
      [2, 3],
      [2, 4],
    ],
  )
  assert.deepEqual(rules.map(cellLabel), ['逐段', '逐段', '代码', '代码'])
  assert.equal(graphSummary(rules).workers, 2)
  assert.equal(graphSummary(rules).reviewers, 2)
  assert.equal(graphSummary(rules).people, 4)
  const revoked = roster.map((p) => ({ ...p, access: 'none' }))
  assert.match(graphAudience(revoked, rules, '').problem, /读取/)
  assert.ok(!graphPreset('dual', revoked, 1).some((r) => r.code))
  assert.equal(graphPreset('dual', roster.slice(1), 2).length, 0)
  assert.equal(graphPreset('dual', [...roster, { ...roster[0], id: 6 }], 2).length, 0)
})
test('执行人互审不产生自环，一对多允许任意发起人', () => {
  const both = graphPreset('mutual', roster, 1)
  assert.equal(both.length, 6)
  assert.equal(roleFor(3, both), '监督兼执行')
  assert.equal(roleFor(2, both), '监督人')
  assert.equal(roleFor(5, both), '')
  const one = graphPreset('many', roster, 5)
  assert.equal(one.length, 4)
  assert.ok(one.every((r) => r.supervisor === 5 && r.executor !== 5))
})
test('只发送给参与关系的成员，不能用点名、失效的版本或坏配置绕过监督', () => {
  const rules = preset()
  assert.deepEqual(graphAudience(roster, rules, '请 @前端 核对').ids.sort(), [1, 2, 3, 4])
  for (const text of ['@全员 做', '@设计 做', '@不存在 做']) {
    assert.equal(graphAudience(roster, rules, text).ids.length, 0)
  }
  assert.ok(graphAudience(roster, rules, '', true).problem)
  for (const edges of [
    [],
    [link(2, 2)],
    [link(2, 7)],
    [link(1, 2), link(1, 2)],
    [{ ...link(1, 2), stages: [] }],
  ]) {
    assert.ok(graphAudience(roster, edges, '').problem)
  }
  assert.equal(cellLabel({ ...link(2, 3), policy: 'notify' }), '提醒')
  assert.equal(cellLabel({ ...link(2, 3), policy: 'confirm' }), '裁决')
})
test('旧版双人设置可沿用，删除或主动清空后不能自动换人', () => {
  assert.equal(initialGraph(roster, { revision: 0, rules: [] }, '[2,3]').length, 1)
  assert.equal(initialGraph(roster, { revision: 1, rules: [] }, '[2,3]').length, 0)
  assert.equal(initialGraph(roster, { revision: 0, rules: [] }, '[2,20]').length, 0)
  assert.equal(initialGraph(roster, { revision: 3, rules: preset() }, null).length, 4)
})
test('每个执行人的交付都排在本轮核对之后，其他批次顺序不变', () => {
  const items = [0, 4, 5, 5, 7, 7, 6, 7, 0, 1].map((step, id) => ({
    id,
    batch: id > 7 ? 'b' : 'a',
    step,
    status: id === 2 ? 'stopped' : 'done',
  }))
  assert.deepEqual(
    orderedReplies(items).map((x) => x.id),
    [0, 1, 2, 4, 5, 7, 3, 6, 8, 9],
  )
})

test('批量折叠只覆盖已通过的检查，保留纠偏、失败和仍在核对的进度', async () => {
  const { passedChecks } = await import('../src/supervision.js')
  const rows = ['pass', 'pass', 'correct', 'pass', 'pause', 'pass', 'pass'].map((decision, i) => ({
    id: i,
    batch: 'A',
    step: 7,
    status: i === 6 ? 'running' : 'done',
    steps: [{ decision }],
  }))
  rows.push({ ...rows[0], id: 7, batch: 'B' })
  assert.deepEqual(passedChecks(rows).get('A'), [0, 1, 3, 5])
  assert.equal(passedChecks(rows).has('B'), false)
})

test('CTO 和测试岗位群能选中唯一质量负责人，存在重复角色时必须手选', () => {
  const cto = roster.map((p) => (p.id === 2 ? { ...p, role: '质量负责人' } : p))
  assert.equal(graphPreset('dual', cto, 1).length, 4)
  assert.equal(
    graphPreset(
      'dual',
      cto.concat([
        { role: '性能测试工程师', id: 6 },
        { role: '自动化测试工程师', id: 7 },
      ]),
      1,
    ).length,
    4,
  )
  assert.equal(graphPreset('dual', cto.concat([{ role: '质量负责人', id: 7 }]), 1).length, 0)
})
