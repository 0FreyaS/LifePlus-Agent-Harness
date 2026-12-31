import type { Interrupt, Task } from './api'

export type Mode = 'demo' | 'live'
export type Domain = 'music' | 'local_life' | 'navigation'
export const domains: Record<Domain, string> = { music: '音乐', local_life: '本地生活', navigation: '地点' }
export const modes: Record<Mode, string> = { demo: '离线演示', live: '真实模型' }

export type Suggestion = { index: number; version: number; reason: string }
export type Trial = {
  rule: string; support: number; wins: number; required: number; cards: number; limit: number
  replaces?: string | null; needs_contrast?: string[]
}
export type Change = {
  seq: number; event: 'proposed' | 'promoted' | 'rejected' | 'rollback' | 'reverted'
  rule: string; version: number; next_support?: number; support?: number; previous?: number
  replaces?: string | null
  wins?: number; reason?: 'regression' | 'counterexample' | 'insufficient_transfer' | 'indistinguishable'
}
export type Policy = {
  indistinguishable?: string[]
  version: number; samples: number; shown: number; matched: number; excluded: number
  audit: {
    after: number; due: string[]; checked: number; matched: number; partial?: number
    outstanding?: { rule: string; alternatives: string[] }[]
  }
  rules: string[]; trial: Trial | null; history: Change[]
}
export type Observation = {
  seq: number; task_id: string; domain: Domain; at: string; picked: number; shown: number | null; excluded: boolean
  blind_match: boolean | null; partial_check?: boolean
}
export function describeChoice(row: Observation) {
  if (row.excluded) return '已排除'
  if (row.shown) return '推荐第 ' + row.shown + ' 项'
  if (row.partial_check) return '无提示 · 仍需区分'
  if (row.blind_match === true) return '无提示 · 一致'
  if (row.blind_match === false) return '无提示 · 偏离'
  return '未推荐'
}
export type Profile = {
  mode: Mode; enabled: boolean; domains: Record<Domain, Policy>; recent: Observation[]
  max_history: number; retention_days: number; min_support: number; validation_wins: number
}

export function candidateDetail(item: Record<string, unknown>) {
  const parts = [item.address || item.singer || item.album]
  function metric(value: unknown, unit: string, max = Infinity) {
    if (typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= max) parts.push(value + unit)
  }
  metric(item.distance_m, ' 米')
  metric(item.rating, ' 分', 5)
  metric(item.cost, ' 元/人')
  return parts.filter(Boolean).join(' · ')
}

export function hintFor(interrupt: Interrupt, currentVersion?: number) {
  if (currentVersion !== undefined && interrupt.learning?.version !== currentVersion) return null
  const suggestion = interrupt.learning?.suggestion
  if (interrupt.kind !== 'selection' || interrupt.field || interrupt.expired || !suggestion) return null
  if (!Number.isSafeInteger(suggestion.index) || suggestion.index < 1 ||
    suggestion.index > (interrupt.candidates?.length || 0) || suggestion.version !== interrupt.learning?.version ||
    !(suggestion.version > 0) || !suggestion.reason) return null
  return suggestion
}

export function contrastText(labels?: string[]) {
  if (!labels?.length) return ''
  const parts = labels.map(s => s.split(' · '))
  if (parts.every(row => row.length === 2 && row[0] === parts[0][0])) {
    return parts[0][0] + '的' + parts.map(row => '「' + row[1] + '」').join('、')
  }
  return labels.join('、')
}

export function describeChange(change: Change) {
  if (change.replaces) {
    if (change.event === 'proposed') return ['提出新偏好', '撤回「' + change.replaces + '」后，' +
      change.support + ' 个新会话在两项同时出现时支持此选择']
    if (change.event === 'promoted') return ['偏好已更新', '从「' + change.replaces + '」切换，另经 ' +
      change.wins + ' 个新会话验证 · v' + change.version]
  }
  switch (change.event) {
    case 'proposed': return ['提出规则', change.support + ' 次选择支持，开始静默验证']
    case 'promoted': return ['规则生效', change.wins + ' 个新会话验证通过 · v' + change.version]
    case 'rollback': return ['手动回退', '已撤回 v' + change.previous + '，再次提出需 ' + change.next_support + ' 次支持']
    case 'reverted': return ['自动回退', '因连续偏离选择而撤回 v' + change.previous + '，再次提出需 ' + change.next_support + ' 次支持']
    case 'rejected': {
      if (change.reason === 'indistinguishable') return ['暂缓判断', '现有记录仍不足以区分偏好，未提高下次验证门槛']
      const reason = change.reason === 'regression' ? '会影响原有正确选择' :
        change.reason === 'counterexample' ? '新选择与规则不符' : '验证期内证据不足'
      return ['未通过验证', reason + '，再次提出需 ' + change.next_support + ' 次支持']
    }
  }
}

const titles = ['山间晨雾', '海风来信', '雨后长街', '云边灯塔', '晚星入海', '夜航日记', '春日来电', '白露未晞']
export function demoQuery(domain: Domain, samples: number) {
  if (domain === 'navigation') return '导航去西湖'
  if (domain === 'local_life') return '找附近的咖啡店'
  return '搜索歌曲《' + titles[samples % titles.length] + '》'
}

// A live card or a different task can never be answered from the offline exercise.
export function isDemoSelection(task: Task, domain: Domain, session: string) {
  return task.mode === 'demo' && task.session_id === session && task.status === 'waiting_user' &&
    task.domain === domain && task.interrupt?.domain === domain && task.interrupt?.kind === 'selection' &&
    !task.interrupt.field && !task.interrupt.expired && Boolean(task.interrupt.candidates?.length)
}
