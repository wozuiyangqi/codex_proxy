import test from 'node:test'
import assert from 'node:assert/strict'
import { mavenIssue, developmentGrants, sameDatabase } from '../src/development.js'
import { stagesFor } from '../src/flow.js'
import { liveLabel } from '../src/presentation.js'

const dev = { id: 2, name: '开发', maven: { mode: 'auto' }, access: 'auto' }

test('a run requires one explicitly selected, authorized editor and a bound project', () => {
  assert.match(mavenIssue('', [dev], null), /项目/)
  assert.match(mavenIssue('/project', [], null), /一位/)
  assert.match(mavenIssue('/project', [dev, dev], null), /一位/)
  assert.match(mavenIssue('/project', [dev], { id: 1 }), /共享/)
  assert.match(mavenIssue('/project', [{ ...dev, access: 'propose' }], null), /自动/)
  assert.match(mavenIssue('/project', [{ ...dev, maven: { mode: 'verify' } }], null), /无人值守/)
  assert.equal(mavenIssue('/project', [dev], null), '')
})

test('old profiles default off, and editing grants cannot mutate active roster', () => {
  for (const grant of Object.values(developmentGrants(null))) assert.equal(grant.mode, 'none')
  const config = developmentGrants(dev)
  config.maven.mode = 'none'
  assert.equal(dev.maven.mode, 'auto')
  assert.equal(config.maven.retries, 3)
  const legacy = { name: 'orders', user: 'dev', port: 3306 }
  assert.ok(sameDatabase(legacy, { ...legacy, host: '127.0.0.1' }))
  assert.ok(!sameDatabase(legacy, { ...legacy, host: 'db.example.org' }))
})

test('Maven progress follows the verified gate even if an editor says done', () => {
  const chain = { mode: 'maven', people: [dev], rules: [], workers: [2], dependencies: [] }
  const gate = {
    member: 2,
    step: 1,
    id: 9,
    model: 'Maven',
    status: 'running',
    detail: '2/3 · api · 正在编译和测试',
  }
  const rows = [gate, { member: 2, step: 1, id: 10, status: 'done' }]
  let state = stagesFor(chain, rows, true)[0]
  assert.equal(state.title, '逐模块验收')
  assert.equal(state.nodes[0].state, 'running')
  assert.match(state.nodes[0].label, /2\/3/)
  assert.equal(liveLabel(gate, 1), gate.detail)
  gate.status = 'failed'
  assert.equal(stagesFor(chain, rows, false)[0].nodes[0].state, 'failed')
})

test('the final verified status follows all member replies, without reordering other batches', async () => {
  const { orderedReplies } = await import('../src/supervision.js')
  const rows = [
    { id: 1, batch: 'a', step: 0 },
    { id: 2, batch: 'a', step: 1, model: 'Maven', role: '无人值守验收' },
    { id: 3, batch: 'a', step: 1, model: 'other' },
    { id: 4, batch: 'b', step: 0 },
  ]
  assert.deepEqual(
    orderedReplies(rows).map((row) => row.id),
    [1, 3, 2, 4],
  )
})
