/** @type {Array<'read'|'confirm'|'auto'>} */
const levels = ['read', 'confirm', 'auto']

export function windowModes(cap) {
  return levels.slice(0, levels.indexOf(cap) + 1)
}

/** Keep the chosen mode on a roster refresh. A permission edit can only narrow it.
 * @param {unknown} cap
 * @param {'read'|'confirm'|'auto'|'none'} [prior]
 */
export function windowMode(cap, prior) {
  const choices = windowModes(cap)
  return prior && prior !== 'none' && choices.includes(prior) ? prior : choices.at(-1) || 'read'
}

export function remaining(deadline, now) {
  if (deadline == null) return '直到本轮结束'
  const n = Math.ceil((deadline - now) / 1000)
  if (n <= 0) return '已到期'
  return Math.floor(n / 60) + ':' + String(n % 60).padStart(2, '0')
}

export function windowTime(share, now) {
  if (share.started) return remaining(share.expires, now)
  return share.seconds ? '最多 ' + share.seconds / 60 + ' 分钟' : '直到本轮结束'
}

export function highlight(rect, width, height) {
  if (!rect || !width || !height) return null
  const [x, y, w, h] = rect
  if (x < 0 || y < 0 || w <= 0 || h <= 0 || x + w > width || y + h > height) return null
  return {
    left: (x * 100) / width + '%',
    top: (y * 100) / height + '%',
    width: (w * 100) / width + '%',
    height: (h * 100) / height + '%',
  }
}

/** @param {import('./types').Rule[]} rules
 * @param {import('./types').Dependency[]} deps
 */
export function screenIssue(current, ids, mode, rules = [], deps = []) {
  if (!current || current.started) return ''
  const member = current.member
  if (!ids.includes(member)) return '请选中共享窗口的成员，或先停止共享'
  const worker = rules.some((r) => r.executor === member)
  const onlyLead =
    mode === 'workflow' &&
    rules.some((r) => r.supervisor === member) &&
    !deps.some((d) => d.before === member || d.after === member)
  if (!worker && (mode === 'supervise' || onlyLead)) return '请让共享窗口的成员担任执行人，或先停止共享'
  return ''
}
