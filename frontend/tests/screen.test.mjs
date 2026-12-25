import test from 'node:test'
import assert from 'node:assert/strict'
import {
  windowModes,
  remaining,
  highlight,
  screenIssue,
  windowTime,
  windowMode,
} from '../src/screen.js'
import { stagesFor } from '../src/flow.js'
import { liveLabel } from '../src/presentation.js'

test('no permanent capability increases a one-round grant', () => {
  assert.deepEqual(windowModes(undefined), [])
  assert.deepEqual(windowModes('none'), [])
  assert.deepEqual(windowModes('read'), ['read'])
  assert.deepEqual(windowModes('confirm'), ['read', 'confirm'])
  assert.deepEqual(windowModes('auto'), ['read', 'confirm', 'auto'])
  assert.deepEqual(windowModes('root'), [])
})
test('unlimited sharing lasts for the task only and timer never becomes negative', () => {
  assert.equal(remaining(null, 1), '直到本轮结束')
  assert.equal(remaining(61500, 1000), '1:01')
  assert.equal(remaining(500, 1000), '已到期')
  const pending = { started: false, expires: 181000, seconds: 0 }
  assert.equal(windowTime(pending, 1000), '直到本轮结束')
  assert.equal(windowTime({ ...pending, seconds: 60 }, 1000), '最多 1 分钟')
  assert.equal(windowTime({ ...pending, started: true }, 1000), '3:00')
})
test('a background member refresh cannot increase the mode chosen for this task', () => {
  assert.equal(windowMode('auto'), 'auto')
  assert.equal(windowMode('auto', 'read'), 'read')
  assert.equal(windowMode('auto', 'confirm'), 'confirm')
  assert.equal(windowMode('confirm', 'auto'), 'confirm')
  assert.equal(windowMode('read', 'auto'), 'read')
  assert.equal(windowMode('none', 'auto'), 'read')
})
test('the preview marker uses the actual image size and clips out-of-frame boxes', () => {
  assert.deepEqual(highlight([20, 10, 25, 50], 100, 100), {
    left: '20%',
    top: '10%',
    width: '25%',
    height: '50%',
  })
  assert.equal(highlight([20, 10, 25, 50], 0, 0), null)
  assert.equal(highlight([20, 10, 25, 500], 100, 100), null)
})
test('one window cannot be silently handed to another person or to an unassigned swarm', () => {
  const current = { id: 'current', member: 2, started: false }
  assert.equal(screenIssue(current, [2], 'parallel'), '')
  assert.notEqual(screenIssue(current, [1], 'parallel'), '')
  assert.notEqual(screenIssue(current, [], 'native'), '')
  assert.equal(screenIssue(null, [1], 'auto'), '')
  assert.notEqual(screenIssue(current, [1, 2], 'supervise', [{ executor: 1 }]), '')
  assert.equal(screenIssue(current, [1, 2], 'supervise', [{ executor: 2 }]), '')
})
test('screen approvals have a distinct call chain entry and status', () => {
  const row = {
    member: 1,
    id: 10,
    step: 1,
    status: 'running',
    steps: [
      { title: '其他', status: 'running' },
      { awaiting_screen: true, status: 'running' },
    ],
  }
  const chain = {
    mode: 'parallel',
    people: [{ id: 1, name: '阿拓' }],
    workers: [1],
    rules: [],
    dependencies: [],
  }
  const node = stagesFor(chain, [row], true)[0].nodes[0]
  assert.equal(node.label, '等待窗口操作确认')
  assert.equal(node.pending, true)
  assert.match(liveLabel(row, 1), /窗口操作/)
})
