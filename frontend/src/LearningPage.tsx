import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Check, ChevronRight, Coffee, History, ListChecks, MapPin, Music2, Pause, Play, RefreshCw, RotateCcw, ShieldCheck, Sprout, Trash2 } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from './api'
import { contrastText, describeChange, describeChoice, domains, modes, type Domain, type Mode, type Profile } from './learning'
import Practice from './Practice'
import './LearningPage.css'

const icons = { music: Music2, local_life: Coffee, navigation: MapPin }
const domainOptions = Object.keys(domains) as Domain[]
const modeOptions = Object.keys(modes) as Mode[]

function PolicyView({ profile, domain, onRollback, busy }: {
  profile: Profile; domain: Domain; onRollback: () => void; busy: boolean
}) {
  const { version, trial, rules, samples, shown, matched, excluded, audit } = profile.domains[domain]
  const unresolved = profile.enabled && contrastText(profile.domains[domain].indistinguishable)
  const needs = contrastText(trial?.needs_contrast)
  const checking = profile.enabled && audit.due.length > 0
  const latest = profile.domains[domain].history[0]
  const retry = latest && ['rollback', 'reverted', 'rejected'].includes(latest.event)
  const current = !profile.enabled ? -1 : trial ? 2 : unresolved ? 0 : version ? 3 : samples && !retry ? 1 : 0
  return <section className="learn-box learn-policy">
    <div className="learn-row">
      <h2><Sprout size={18} />{domains[domain]}偏好</h2>
      {version > 0 && <button className="learn-text" disabled={busy} onClick={onRollback}><RotateCcw size={14} />回退 v{version}</button>}
    </div>
    <ol className="learn-flow" aria-label="学习流程">
      {['收集选择', '提出规则', '跨会话验证', checking ? '无提示复查' : '显示推荐'].map((label, index) =>
        <li key={label} className={current >= index ? 'passed' : ''} aria-current={index === current ? 'step' : undefined}>
          <span>{current > index ? <Check size={15} /> : index + 1}</span>{label}
        </li>)}
    </ol>
    <div className="learn-state" aria-live="polite">
      {checking && <><h3>无提示复查 · v{version}</h3>
        <p>有 {audit.due.length} 条规则等待复查。匹配时暂时隐藏推荐，只用新会话的选择核对预测。连续两次偏离会自动回退。</p>
        {audit.outstanding?.map(row => <p key={row.rule}>「{row.rule}」仍需和{contrastText(row.alternatives)}区分。暂不把相同选择计为复查通过。</p>)}
      </>}
      {trial ? <>
        <h3>验证中 · {trial.rule}</h3>
        <p>{trial.replaces ? '撤回「' + trial.replaces + '」后，' + trial.support + ' 个新会话在两项同时出现时支持新偏好。'
          : trial.support + ' 次选择支持这条规则。'}已在 {trial.wins} / {trial.required} 个新会话中优于原策略。</p>
        <progress aria-label="优于原策略的新会话" value={trial.wins} max={trial.required} />
        {needs && <p>还要排除{needs}的影响。等这些条件指向不同商家后，再根据你的选择判断。</p>}
        <small>静默验证期间隐藏新规则，已观察 {trial.cards} / {trial.limit} 次选择。</small>
      </> : unresolved ? <>
        <h3>暂时无法区分偏好</h3>
        <p>{unresolved}都能解释之前的选择。等这些条件指向不同商家后，再判断哪项更重要。</p>
      </> : rules.length ? !checking && <h3>{profile.enabled ? '推荐依据' : '已保存的规则'} · v{version}</h3> :
        <><h3>{!profile.enabled ? '学习尚未开启' : latest?.event === 'reverted' ? '已自动撤回偏好' :
          samples ? '正在寻找稳定偏好' : '从第一次选择开始'}</h3>
          <p>{retry ? '再次提出「' + latest.rule + '」至少需要 ' + latest.next_support + ' 次新选择支持。' :
            '当相同特征能纠正至少 ' + profile.min_support + ' 次默认预测，系统会提出规则。'}
            随后还要在 {profile.validation_wins} 个新会话中通过验证。</p>
        </>}
      {rules.length > 0 && !checking && <>
        <div className="learn-rules">{rules.map((rule, i) => <span key={i}>{i + 1} · {rule}</span>)}</div>
        <p>每条规则提示 {audit.after} 次后，暂时隐藏推荐进行复查。连续两次偏离选择时自动回退。</p>
      </>}
      <small>初始预测取候选首项，仅作内部比较。推荐保留原顺序，最终由你选择。</small>
    </div>
    <dl className="learn-stats learn-choice-stats">
      <div><dt>有效选择</dt><dd>{samples}</dd></div>
      <div><dt>有提示一致</dt><dd title="推荐与选择一致的次数 / 已完成的推荐次数">{shown ? matched + ' / ' + shown : '—'}</dd></div>
      <div><dt>无提示一致</dt><dd title="复查一致次数 / 有效复查次数">{audit.checked ? audit.matched + ' / ' + audit.checked : '—'}</dd></div>
      <div><dt>已排除</dt><dd>{excluded}</dd></div>
    </dl>
  </section>
}

function Journal({ profile, domain }: { profile: Profile; domain: Domain }) {
  const changes = profile.domains[domain].history
  return <>
    <section className="learn-box">
      <div className="learn-row"><h2><History size={17} />规则变化</h2><small>{domains[domain]}</small></div>
      {changes.length ? <ol className="learn-changes">{changes.map((change, i) => {
        const [title, detail] = describeChange(change)
        return <li key={change.seq + '-' + i} className={change.event}>
          <div><strong>{title}</strong> · {change.rule}</div><small>{detail}</small>
        </li>
      })}</ol> : <p>提出、验证和回退规则时，原因会记录在这里。</p>}
    </section>
    <section className="learn-box">
      <div className="learn-row"><h2><ListChecks size={17} />最近选择</h2><small>全部领域</small></div>
      {profile.recent.length ? profile.recent.map(row =>
        <Link className="learn-choice" key={row.seq} to={'/runs/' + row.task_id}>
          <span>{domains[row.domain]} · 选了第 {row.picked} 项
            <small>{new Date(row.at).toLocaleString('zh-CN', { hour12: false })}</small>
          </span>
          <span className={row.excluded || row.blind_match === false ? 'learn-amber' : ''}>
            {describeChoice(row)}
          </span><ArrowUpRight size={14} />
        </Link>) : <p>有选择记录后，点进对应的执行详情即可复盘。将任务标成 Bad Case 可以排除这条记录。</p>}
    </section>
  </>
}

export default function LearningPage({ onTask }: { onTask: () => void }) {
  const [params, setParams] = useSearchParams()
  const mode = modeOptions.find(value => value === params.get('mode')) ||
    (localStorage.getItem('lifeplus-mode') === 'live' ? 'live' : 'demo')
  const domain = domainOptions.find(value => value === params.get('domain')) || 'music'
  const [snapshot, setSnapshot] = useState<Profile>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirm, setConfirm] = useState<'clear' | 'rollback' | null>(null)
  const request = useRef(0)
  const profile = snapshot?.mode === mode ? snapshot : null
  const policy = profile?.domains[domain]

  async function update(action: () => Promise<Profile>) {
    const id = ++request.current
    setBusy(true)
    setError('')
    setConfirm(null)
    try {
      const result = await action()
      if (id === request.current && result.mode === mode) setSnapshot(result)
    } catch (e) {
      if (id === request.current) setError(e instanceof Error ? e.message : '学习状态加载失败')
    } finally {
      if (id === request.current) setBusy(false)
    }
  }
  const refresh = () => update(() => api.learning(mode))
  useEffect(() => {
    setSnapshot(undefined)
    void refresh()
    return () => { request.current++ }
  }, [mode])
  useEffect(() => { setConfirm(null) }, [domain])

  return <div className="learn-page">
    <header className="learn-heading">
      <div><span className="learn-eyebrow">LIFEPLUS · PREFERENCE LEARNING</span><div className="learn-titles"><h1>学习中心</h1><Link className="learn-entry" to="/learning/planner">规划修复 · RSI<ChevronRight size={15} /></Link></div></div>
      <div className="learn-controls">
        <div className="learn-modes" role="group" aria-label="学习数据范围">
          {modeOptions.map(m => <button key={m} aria-pressed={mode === m} disabled={busy}
            onClick={() => setParams({ mode: m, domain }, { replace: true })}>{modes[m]}</button>)}
        </div>
        <button className="learn-button" title="刷新学习状态" aria-label="刷新学习状态" disabled={busy}
          onClick={() => void refresh()}><RefreshCw size={15} /></button>
      </div>
    </header>
    {error && <div className="learn-error" role="alert">{error} <button className="learn-text" onClick={() => void refresh()}>重新加载</button></div>}
    {!profile && busy && <p role="status">正在加载偏好…</p>}
    {profile && policy && <>
      <section className={'learn-hero' + (profile.enabled ? ' enabled' : '')}>
        <div>
          <div className="learn-hero-title"><span className="learn-dot" />{modes[mode]} · {profile.enabled ? '正在学习' : '学习已关闭'}</div>
          <p>只从你确认并成功完成的候选选择中学习。演示与真实数据分开保存，随时可以暂停或清空。</p>
        </div>
        <button className="learn-button solid" disabled={busy} onClick={() => void update(() => api.configureLearning(mode, !profile.enabled))}>
          {profile.enabled ? <><Pause size={14} />暂停学习</> : <><Play size={14} />开启{mode === 'demo' ? '演示' : '真实模式'}学习</>}
        </button>
      </section>
      <div className="learn-domains" role="group" aria-label="选择学习领域">
        {domainOptions.map(key => {
          const Icon = icons[key]
          return <button key={key} aria-pressed={domain === key} onClick={() => setParams({ mode, domain: key }, { replace: true })}>
            <Icon size={16} />{domains[key]}<span>{profile.domains[key].samples}</span>
          </button>
        })}
      </div>
      {confirm && <div className="learn-confirm" role="alert">
        <div>{confirm === 'clear' ? '清空并关闭「' + modes[mode] + '」下全部领域的学习？此操作无法撤销，原始会话和任务会保留。' :
          '撤回「' + modes[mode] + ' · ' + domains[domain] + '」的 v' + policy.version + '？当前验证也会停止。'}</div>
        <button className="learn-button" onClick={() => setConfirm(null)}>取消</button>
        <button className="learn-button danger" onClick={() => void update(() => confirm === 'clear' ?
          api.clearLearning(mode) : api.rollbackLearning(mode, domain, policy.version))}>{confirm === 'clear' ? '确认清空' : '确认回退'}</button>
      </div>}
      <div className="learn-grid">
        <PolicyView profile={profile} domain={domain} busy={busy} onRollback={() => setConfirm('rollback')} />
        {mode === 'demo' && profile.enabled ?
          <Practice key={domain} domain={domain} samples={policy.samples} version={policy.version} onTask={onTask} onResult={refresh} /> :
          <section className="learn-box learn-help">
            <h2><ShieldCheck size={18} />你掌控每一次选择</h2>
            <ol>
              <li>开启对应模式的学习，已有任务不会被追溯使用。</li>
              <li>在不同会话选择歌曲、商家或地点。完成任务后才会记录。</li>
              <li>未通过验证时不显示新建议。审批和写入权限始终由你掌握。</li>
            </ol>
            {mode === 'live' && <button className="learn-text" onClick={() => setParams({ mode: 'demo', domain })}>
              切到离线演示练习<ChevronRight size={14} /></button>}
          </section>}
        <Journal profile={profile} domain={domain} />
      </div>
      <footer className="learn-footer">
        <span>每个领域最多使用近 {profile.retention_days} 天的 {profile.max_history} 条记录。旧记录分批移出，暂停保留现有记录。</span>
        <button className="learn-text" disabled={busy || (!profile.enabled && !profile.recent.length)}
          onClick={() => { setConfirm('clear'); document.querySelector('.learn-domains')?.scrollIntoView({ block: 'center' }) }}>
          <Trash2 size={14} />清空{mode === 'demo' ? '演示' : '真实模式'}学习</button>
      </footer>
    </>}
  </div>
}
