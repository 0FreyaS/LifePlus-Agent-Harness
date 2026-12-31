export const guards = {
  shape: '仅看错误结构', cue: '结合用户表述', source: '限定来源领域', source_cue: '同时限定两者',
}

export function pairedScores(current: number[], control: number[]) {
  if (!current.length || current.length !== control.length) throw new Error('练习结果缺少配对记录')
  const changes = current.map((score, i) => score - control[i])
  const mean = (scores: number[]) => scores.reduce((sum, n) => sum + n, 0) / scores.length
  return {
    mean: mean(current), baseline: mean(control), difference: mean(changes), changes,
    wins: changes.filter(n => n > 0).length, ties: changes.filter(n => n === 0).length,
    losses: changes.filter(n => n < 0).length,
  }
}
export const edits = {
  name: '读取选中项的名称', location: '读取选中地点的坐标', id: '读取选中项的 ID',
  details: '将证据交给 details 字段', defer: '保留模型重试',
}
export const plannerModes = { off: '关闭', shadow: '只观察', assist: '辅助修复' }
export type PlannerMode = keyof typeof plannerModes
export type Guard = keyof typeof guards
export type Credit = Record<Guard, number>
export type RepairRule = {
  guard: Guard; shape: string; source: string; cue: string; effect: string; edit: keyof typeof edits
}
export type Mutation = RepairRule & {
  seq: number; version: number; event: 'proposed' | 'promoted' | 'retired' | 'rejected'
  support?: number; wins?: number; reason?: string; parent?: number; previous?: number; parents?: number[]
}
export type Step = {
  case: string; included: boolean; shape: string; source: string; field: string; edit: keyof typeof edits; credit: Credit
  version: number; skills: number; changes: Mutation[]; guard: Guard | null; probe_wins: number | null
}
export type ReplayScore = { repaired: number; incorrect: number; unsafe: number; blocked: number; rejected: number; untouched: number }
export type Replay = {
  train: number; admitted: number; held_out: number; repairable: number; valid: number; controls: number
  counterexample: boolean; timeline: Step[]; fixture_sha256: string
  methods: Record<'adaptive_search' | 'fixed_search' | 'grammar_only' | 'no_learning', ReplayScore>
  scope_challenge: { requires_retry: number; methods: Record<'adaptive_search' | 'grammar_only' | 'combined' | 'request_check', ReplayScore> }
}
export const states = {
  verified_pair: '已核验', counterexample: '反例', applied: '已应用', pending: '待回执', excluded: '已排除',
}
const signals = {
  bad_case: '已人工标注', unverified: '没有完整的正向回执', uncertain: '请求超出规则适用范围',
  tool_failure: '工具作业失败', write_mismatch: '保存内容与审批或回执不一致', execution_failed: '执行未完成', cancelled: '已取消或拒绝',
  applied: '辅助结果不作独立教学', pending: '尚无结论', verified_pair: '重试通过核验', counterexample: '独立重试采用了其他绑定',
}
type Attribution = { signal?: keyof typeof signals; reviewed?: number; credit_delta?: Partial<Credit> }

export function attributionText(row: Attribution) {
  if (!row.signal || !signals[row.signal]) return ''
  const scores = (Object.keys(guards) as Guard[]).flatMap(name => {
    const value = row.credit_delta?.[name]
    return value ? [guards[name] + (value > 0 ? ' +' : ' ') + value] : []
  })
  const cleared = row.reviewed ? ' · 本轮覆盖 ' + row.reviewed + ' 次待复查记录' : ''
  return signals[row.signal] + ' · ' + (scores.length ? scores.join('，') : '提案分不变') + cleared
}

export const comparisons = { shadow: '只观察', audit: '定期复查' }
type Comparison = { kind: keyof typeof comparisons; version: number; edit: keyof typeof edits; outcome: 'agreed' | 'conflicted' }
export function comparisonText(row: Comparison) {
  return comparisons[row.kind] + ' · v' + row.version + ' 预测「' + edits[row.edit] + '」，' +
    (row.outcome === 'agreed' ? '与重试一致' : '与重试冲突')
}
export type PlannerState = {
  state: PlannerMode; credit: Credit; version: number; verified_pairs: number; counterexamples: number
  programs: number; program_limit: number
  applied: number; verified_applications: number; pending: number; excluded: number; audit_after: number; due: number[]
  changes: Mutation[]; skills: (RepairRule & { version: number })[]
  trials: (RepairRule & { wins: number; required: number; support: number; parents: number[] })[]
  proof_gaps?: { version: number; unresolved: number; contexts: number }[]
  comparisons: Record<keyof typeof comparisons, { agreed: number; conflicted: number }>
  recent: (Attribution & { seq: number; task_id: string; state: keyof typeof states; edit: keyof typeof edits; comparison: Comparison | null })[]
  retention_days: number; max_history: number
}

export function reviewText(info: Pick<PlannerState, 'due' | 'proof_gaps'>, version: number) {
  const gap = info.proof_gaps?.find(item => item.version === version)
  if (gap) return gap.unresolved + ' 次记录缺少完整证据，暂停这条辅助修复。需在新会话分别复查 ' +
    gap.contexts + ' 种来源与绑定条件。同一条件可合并复查，不重复原操作。'
  return info.due.includes(version) ? '已到定期复查时间，下次将交回模型独立重试。' : ''
}

export function changeText(row: Mutation): string {
  const reasons: Record<string, string> = {
    counterexample: '新反例', bad_case: '人工标注', execution_failed: '执行失败', write_mismatch: '保存核验不一致', manual: '手动撤回',
    dependent_version: '上游规则已撤回', insufficient_transfer: '验证期内证据不足', regression: '与历史证据冲突',
  }
  const reason = reasons[row.reason || ''] || '证据变化'
  const origin = row.parents?.length ? '由 ' + row.parents.map(v => 'v' + v).join(' 与 ') + ' 迁移 · ' : ''
  switch (row.event) {
    case 'proposed': return origin + '提出修复 · ' + guards[row.guard] + ' · ' + row.support + ' 个会话支持'
    case 'promoted': return origin + '通过 ' + row.wins + ' 个新会话验证 · v' + row.parent + ' → v' + row.version
    case 'rejected': return reason + '，放弃「' + guards[row.guard] + '」'
    case 'retired': return reason + '，撤回 v' + row.previous
  }
}

export function describeStep(step: Step): string {
  const fields: Record<string, string> = {
    destination: '终点', origin: '起点', anchor: '搜索参考点', poi_id: '商家 ID', details: '保存内容',
  }
  const field = fields[step.field] || step.field
  if (step.field === 'details') return '保存任务用了无效的接收字段，重试改成 details 并保留原始证据。'
  if (step.field === 'poi_id') return '商家详情引用了不存在的 poi_id，重试从选中项读取 id。'
  return '规划器把整个地点对象传给了' + field + '。重试改为' + (step.edit === 'name' ? '读取名称' : '读取坐标') + '。'
}
