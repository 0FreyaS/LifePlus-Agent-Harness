import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, ArrowUpRight, ChevronRight, FlaskConical, GitBranch, History, RefreshCw, RotateCcw, ShieldCheck, Trash2 } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from './api'
import {
  attributionText, changeText, comparisons, comparisonText, describeStep, edits, guards, plannerModes, reviewText, states,
  type Credit, type Guard, type PlannerMode, type PlannerState, type Replay,
} from './plannerLearning'
import './LearningPage.css'
import './PlannerLearningPage.css'
import PracticeStudy from './PracticeStudy'

const MemoryStudy = lazy(() => import('./MemoryStudy'))

function Strategy({ credit }: { credit: Credit }) {
  return <section className="learn-box">
    <h2><GitBranch size={17} />下一轮怎么提规则</h2>
    <p>当支持会话数相同时，优先采用得分高的条件。</p>
    <div className="strategy-rows">
      {(Object.keys(guards) as Guard[]).map(key => {
        const value = credit[key]
        return <div key={key}>
          <span>{guards[key]}</span>
          <span className="strategy-track" aria-hidden="true">
            <i className={value < 0 ? 'loss' : ''} style={{ width: Math.abs(value) / 12 * 50 + '%' }} />
          </span>
          <strong>{value > 0 ? '+' : ''}{value}</strong>
        </div>
      })}
    </div>
    <small>独立验证命中加 1 分，出现反例扣 3 分。分数只影响提案顺序，无法降低验证门槛。</small>
  </section>
}

function ReplayPanel() {
  const [counterexample, setCounterexample] = useState(true)
  const [position, setPosition] = useState(3)
  const [data, setData] = useState<Replay>()
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let ignore = false
    setError('')
    api.plannerReplay(counterexample).then(r => { if (!ignore) setData(r) })
      .catch(e => { if (!ignore) setError(e.message) })
    return () => { ignore = true }
  }, [counterexample, retry])

  if (error) return <div className="learn-error" role="alert">{error} <button className="learn-text" onClick={() => setRetry(retry + 1)}>重试</button></div>
  if (data?.counterexample !== counterexample) return <p role="status">正在回放独立会话…</p>
  const step = data.timeline[position - 1]
  const methods = data.methods
  const challenge = data.scope_challenge
  const later = data.timeline[6].guard
  const names = { no_learning: '不启用学习', fixed_search: '固定提案顺序', adaptive_search: '自适应提案', grammar_only: '直接按语法修复' }

  return <>
    <div className="learn-hero enabled">
      <div>
        <div className="learn-hero-title"><FlaskConical size={17} />改变一次反馈，观察后续策略</div>
        <p>第 3 轮要求按名称导航。只改变是否采纳这条反例。{data.train} 轮合成回放使用实际校验逻辑，不调用模型或工具，也不写入个人学习记录。</p>
      </div>
      <div className="learn-modes" role="group" aria-label="第 3 轮反馈">
        <button aria-pressed={counterexample} onClick={() => setCounterexample(true)}>采纳反例</button>
        <button aria-pressed={!counterexample} onClick={() => setCounterexample(false)}>排除反例</button>
      </div>
    </div>
    <div className="learn-grid planner-grid">
      <section className="learn-box">
        <div className="learn-row"><h2><History size={17} />第 {position} 轮</h2>
          <small>已通过 {step.skills} 条修复 · v{step.version}</small>
        </div>
        <div className="replay-range">
          <button className="learn-button" aria-label="上一轮" disabled={position <= 1} onClick={() => setPosition(position - 1)}><ArrowLeft size={15} /></button>
          <input type="range" aria-label="查看学习轮次" min={1} max={data.train} value={position} onChange={e => setPosition(Number(e.target.value))} />
          <button className="learn-button" aria-label="下一轮" disabled={position >= data.train} onClick={() => setPosition(position + 1)}><ArrowRight size={15} /></button>
        </div>
        <div className="learn-state" aria-live="polite">
          <code>{step.shape}</code>
          <p>{describeStep(step)}</p>
          {!step.included && <div className="planner-event rejected">已排除此条反馈，规则和得分保持不变。</div>}
          {step.changes.map((row, index) => <div key={index} className={'planner-event ' + row.event}>{changeText(row)}</div>)}
          {step.guard && <small>正在验证「{guards[step.guard]}」 · 已命中 {step.probe_wins} / 2 个新会话</small>}
          {!step.guard && !step.changes.length && <small>保留本次经验，等待更多独立证据。</small>}
        </div>
        <div className="planner-jumps">{[1, 2, 3, 5, 7, 10, data.train].map(value =>
          <button key={value} className="learn-button" aria-pressed={position === value} onClick={() => setPosition(value)}>{value}</button>)}</div>
        {later && <p>第 7 轮遇到相似的起点错误时，系统会优先尝试「{guards[later]}」。</p>}
      </section>
      <Strategy credit={step.credit} />
      <section className="learn-box">
        <h2><ShieldCheck size={17} />冻结后再测试</h2>
        <p>{data.train} 轮中采纳 {data.admitted} 条反馈。冻结策略后，四种方法面对相同的 {data.held_out} 个新任务。下表统计能在本地直接修复的数量。</p>
        <div className="planner-score">
          {(Object.keys(names) as (keyof typeof names)[]).map(key =>
            <div key={key} className={key === 'adaptive_search' ? 'focus' : ''}>
              <span>{names[key]}</span>
              <progress max={data.repairable} value={methods[key].repaired} aria-label={names[key]} />
              <strong>{methods[key].repaired} / {data.repairable}</strong>
            </div>)}
        </div>
        <small>自适应策略保留 {methods.adaptive_search.untouched} / {data.valid} 个正确计划，对 {methods.adaptive_search.blocked} / {data.controls} 个不该修改的计划放弃修复。</small>
      </section>
      <section className="learn-box">
        <h2><GitBranch size={17} />格式对了，内容也对吗</h2>
        <p>用户只想保存选中的一项。直接改字段能通过格式校验，却可能把整份检索结果传给保存任务。</p>
        <div className="learn-state planner-veto">
          <h3>另测 {challenge.requires_retry} 个需要重试的样例</h3>
          <p>直接按语法修复会误改 {challenge.methods.grammar_only.unsafe} 个。加入反例后，学习策略放弃了 {challenge.methods.adaptive_search.blocked} 个。</p>
          <small>单独核对请求范围也能拦下 {challenge.methods.request_check.blocked} 个。实际辅助修复同时检查这两层。</small>
        </div>
      </section>
    </div>
    <p className="planner-note">合成样例用于解释规则的演变，无法推断真实模型的准确率或成本。切到「我的策略」查看自己的任务记录。</p>
  </>
}

type Command = 'assist' | 'erase' | 'rollback'
function PersonalPanel() {
  const [info, setInfo] = useState<PlannerState>()
  const [confirm, setConfirm] = useState<Command | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const request = useRef(0)
  async function update(action: () => Promise<PlannerState>) {
    const id = ++request.current
    setBusy(true)
    setError('')
    setConfirm(null)
    try {
      const result = await action()
      if (request.current === id) setInfo(result)
    } catch (e) {
      if (request.current === id) setError(e instanceof Error ? e.message : '策略加载失败')
    } finally {
      if (request.current === id) setBusy(false)
    }
  }
  useEffect(() => {
    void update(api.plannerLearning)
    return () => { request.current++ }
  }, [])
  const changeMode = (mode: PlannerMode) => mode === 'assist' ? setConfirm(mode) : void update(() => api.setPlannerLearning(mode))
  const prompts = {
    assist: '允许已验证的规则在真实任务中修复一个无效的依赖字段，替代本轮模型重试。写入仍要你确认。',
    rollback: '回退到上一版修复策略并停止正在验证的候选。已完成的任务会保留。',
    erase: '清空并关闭你在所有模型配置下的规划学习，包括规则和验证记录。原有任务会保留。此操作不可撤销。',
  }
  return <>
    {error && <div role="alert" className="learn-error">{error} <button className="learn-text" onClick={() => void update(api.plannerLearning)}>刷新</button></div>}
    {!info && busy && <p role="status">正在读取个人策略…</p>}
    {info && <>
      <div className={'learn-hero' + (info.state === 'off' ? '' : ' enabled')}>
        <div><div className="learn-hero-title"><span className="learn-dot" />真实任务 · {plannerModes[info.state]}</div>
          <p>只观察时，模型按原流程重试。辅助修复只处理已通过独立验证的错误，连续应用 {info.audit_after} 次后再由模型独立复查。</p>
        </div>
        <div className="learn-modes" role="group" aria-label="规划学习模式">
          {(Object.keys(plannerModes) as PlannerMode[]).map(mode =>
            <button key={mode} disabled={busy} aria-pressed={mode === info.state} onClick={() => changeMode(mode)}>{plannerModes[mode]}</button>)}
        </div>
      </div>
      {confirm && <div className="learn-confirm" role="alert"><div>{prompts[confirm]}</div>
        <button className="learn-button" onClick={() => setConfirm(null)}>取消</button>
        <button className="learn-button solid" onClick={() => void update(() => confirm === 'erase' ? api.clearPlannerLearning() :
          confirm === 'rollback' ? api.rollbackPlanner(info.version) : api.setPlannerLearning('assist'))}>
          {confirm === 'assist' ? '开启辅助修复' : confirm === 'rollback' ? '确认回退' : '确认清空'}</button>
      </div>}
      <div className="learn-grid planner-grid">
        <section className="learn-box">
          <div className="learn-row"><h2><ShieldCheck size={17} />已验证修复 · v{info.version}</h2>
            <button className="learn-text" disabled={busy} onClick={() => void update(api.plannerLearning)}><RefreshCw size={14} />刷新</button>
          </div>
          <dl className="learn-stats">
            <div><dt>有效重试</dt><dd>{info.verified_pairs}</dd></div>
            <div><dt>反例</dt><dd>{info.counterexamples}</dd></div>
            <div><dt>已核验应用</dt><dd>{info.applied ? info.verified_applications + ' / ' + info.applied : '—'}</dd></div>
          </dl>
          {info.skills.length === 0 && <p>同类错误需要至少 2 个独立会话提供一致的重试结果，再由 2 个新会话验证。自行修复的结果不能当作教学样本。</p>}
          {info.skills.length > 0 && <p>{info.skills.length} 条绑定修复已分别验证，占用 {info.programs} / {info.program_limit} 组执行条件。未验证的写法仍交回模型重试。</p>}
          {info.skills.map(skill => <div className="learn-state planner-veto" key={skill.version}>
            <code>v{skill.version} · {skill.shape}</code>
            <p>{skill.effect} · {guards[skill.guard]} {skill.source} {skill.cue}</p>
            {info.due.includes(skill.version) && <small>{reviewText(info, skill.version)}</small>}
          </div>)}
          {info.trials.map(item => <div key={item.shape} className="learn-state planner-veto">
            <code>{item.shape}</code>
            <p>验证中 · {item.effect} · {item.wins} / {item.required}</p>
            {!!item.parents.length && <small>根据 {item.parents.map(v => 'v' + v).join(' 与 ')} 提出。仍需新会话验证后才能应用。</small>}
          </div>)}
          {!!info.version && <button className="learn-text" disabled={busy} onClick={() => setConfirm('rollback')}><RotateCcw size={14} />回退 v{info.version}</button>}
        </section>
        <div className="planner-feedback">
          <Strategy credit={info.credit} />
          <section className="learn-box">
            <h2><FlaskConical size={17} />与独立重试的对照</h2>
            <p>先预测再重试，只统计有完整执行回执的新会话。一致次数不代表任务准确率。</p>
            {(Object.keys(comparisons) as (keyof typeof comparisons)[]).map(key => {
              const { agreed, conflicted } = info.comparisons[key]
              return <div className="learn-row" key={key}><span>{comparisons[key]}</span>
                {agreed + conflicted === 0 ? <small>暂无对照</small> :
                  <span>一致 {agreed} · <span className={conflicted ? 'learn-amber' : ''}>冲突 {conflicted}</span></span>}
              </div>
            })}
          </section>
        </div>
        <section className="learn-box">
          <h2><History size={17} />策略变化</h2>
          {info.changes.length === 0 ? <p>规则被提出、验证、否决或撤回时，记录会出现在这里。</p> :
            <ol className="learn-changes">{info.changes.map((item, index) =>
              <li className={item.event} key={index}>{changeText(item)}<small>{item.shape}</small></li>)}</ol>}
        </section>
        <section className="learn-box">
          <h2>最近任务</h2>
          <p>待回执 {info.pending} · 已排除 {info.excluded}。工具失败会撤回已应用的修复，新记录不因此扣分。人工标注后会重新核对相关规则。</p>
          {info.recent.map(row => <Link key={row.seq} className="learn-choice" to={'/runs/' + row.task_id}>
            <span>{edits[row.edit]}{row.signal && <small>{attributionText(row)}</small>}
              {row.comparison && <small>{comparisonText(row.comparison)}</small>}</span>
            <span>{states[row.state]}</span><ArrowUpRight size={15} /></Link>)}
        </section>
      </div>
      <div className="learn-footer">
        <span>按账号与模型配置隔离，最多使用近 {info.retention_days} 天的 {info.max_history} 条记录。候选偏好开关独立。</span>
        <button disabled={busy} className="learn-text" onClick={() => { setConfirm('erase'); window.scrollTo(0, 0) }}><Trash2 size={13} />清空规划学习</button>
      </div>
    </>}
  </>
}

export default function PlannerLearningPage() {
  const [params, setParams] = useSearchParams()
  const measured = params.get('view') === 'memory'
  const personal = params.get('view') === 'personal'
  const study = params.get('view') === 'practice'
  return <div className="learn-page planner-page">
    <header className="learn-heading">
      <div><span className="learn-eyebrow">LIFEPLUS · RECURSIVE SELF-IMPROVEMENT</span>
        <div className="learn-titles"><h1>规划修复</h1><Link className="learn-entry" to="/learning">候选偏好<ChevronRight size={15} /></Link></div>
      </div>
      <div className="learn-modes" role="group" aria-label="规划学习视图">
        <button aria-pressed={!personal && !study && !measured} onClick={() => setParams({}, { replace: true })}>实验回放</button>
        <button aria-pressed={study} onClick={() => setParams({ view: 'practice' }, { replace: true })}>自主选题</button>
        <button aria-pressed={measured} onClick={() => setParams({ view: 'memory' }, { replace: true })}>模型实测</button>
        <button aria-pressed={personal} onClick={() => setParams({ view: 'personal' }, { replace: true })}>我的策略</button>
      </div>
    </header>
    {measured ? <Suspense fallback={<p role="status">正在读取实测归档…</p>}><MemoryStudy /></Suspense>
      : personal ? <PersonalPanel /> : study ? <PracticeStudy /> : <ReplayPanel />}
  </div>
}
