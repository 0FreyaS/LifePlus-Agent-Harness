import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Check, FlaskConical, RotateCw } from 'lucide-react'
import { Link } from 'react-router-dom'
import { api, type Task } from './api'
import { demoQuery, isDemoSelection, type Domain } from './learning'
import CandidateList from './CandidateList'
import { interruptExpired } from './freshness'

type Props = {
  domain: Domain
  samples: number
  version: number
  onTask: () => void
  onResult: () => Promise<void>
}

const examples = {
  music: '例如，试试在不同歌曲中选现场版。',
  local_life: '例如，试试在咖啡店里选评分最高的一家。',
  navigation: '例如，试试反复选择同一个地点。',
}

async function waitForTask(id: string, session: string, signal: AbortSignal, finishing = false) {
  const deadline = Date.now() + 12000
  while (!signal.aborted && Date.now() < deadline) {
    const task = await api.task(id)
    if (task.id !== id || task.mode !== 'demo' || task.session_id !== session) throw Error('任务与演示会话不匹配')
    if (!finishing && task.status === 'waiting_user') return task
    if (['failed', 'cancelled', 'interrupted', 'partial'].includes(task.status)) throw Error('任务未完成，请查看执行详情')
    if (task.status === 'completed') {
      // The status commits just before the learning record. Wait for the terminal event.
      if ((await api.trace(id)).some(event => event.type === 'task.completed')) return task
    }
    await new Promise(resolve => window.setTimeout(resolve, 150))
  }
  throw Error('演示时间较长，请打开原会话查看进度')
}

export default function Practice({ domain, samples, version, onTask, onResult }: Props) {
  const [task, setTask] = useState<Task | null>(null)
  const [session, setSession] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [now, setNow] = useState(Date.now())
  const active = useRef<AbortController>()
  const query = demoQuery(domain, samples)
  useEffect(() => () => active.current?.abort(), [])
  useEffect(() => {
    if (task?.status !== 'waiting_user') return
    const interval = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(interval)
  }, [task])

  async function run(pick?: number) {
    if (active.current) return
    const controller = new AbortController()
    const { signal } = controller
    active.current = controller
    setBusy(true)
    setError('')
    try {
      if (pick === undefined) {
        setTask(null)
        setSession('')
        const { id } = await api.createSession()
        if (signal.aborted) return
        setSession(id)
        const { task_id } = await api.submit(id, query, 'demo')
        const next = await waitForTask(task_id, id, signal)
        if (!isDemoSelection(next, domain, id)) throw Error('本轮没有可用的演示候选，请打开会话查看')
        if (!signal.aborted) setTask(next)
      } else {
        if (!task?.interrupt || !isDemoSelection(task, domain, session) || interruptExpired(task.interrupt))
          throw Error('候选已失效，请打开会话刷新')
        await api.resume(task.id, task.interrupt, 'answer', { index: pick })
        const finished = await waitForTask(task.id, session, signal, true)
        if (!signal.aborted) {
          setTask(finished)
          await onResult()
        }
      }
    } catch (e) {
      if (!signal.aborted) setError(e instanceof Error ? e.message : '演示运行失败')
    } finally {
      if (!signal.aborted) {
        active.current = undefined
        setBusy(false)
        onTask()
      }
    }
  }

  const pending = task?.status === 'waiting_user' && task.interrupt
  return <section className="learn-box learn-lab">
    <div className="learn-row">
      <h2><FlaskConical size={17} />试一轮</h2><span className="learn-chip">模拟工具</span>
    </div>
    <p>每轮创建一个独立演示会话，选择会计入演示学习。{samples === 0 ? examples[domain] : '请按现在的偏好选择。'}</p>
    <div className="learn-prompt" aria-live="polite">
      {task?.status === 'completed' ? <><Check size={16} />{task.answer}</> : task?.query || query}
    </div>
    {error && <p className="learn-error" role="alert">{error}</p>}
    {pending && !error && !interruptExpired(pending, now) ?
      <CandidateList card={pending} currentVersion={version} busy={busy} onPick={index => void run(index)} /> :
      <button type="button" className="learn-button solid learn-start" disabled={busy} onClick={() => void run()}>
        {busy ? '处理中…' : task?.status === 'completed' ? <>下一轮 · {query}<ArrowRight size={16} /></> :
          error || pending ? <><RotateCw size={15} />重新开始一轮</> : <>获取候选<ArrowRight size={16} /></>}
      </button>}
    {pending && interruptExpired(pending, now) && <p>候选已过期，可在原会话刷新。</p>}
    {session && <div className="learn-lab-links">
      <Link to={'/chat/' + session}>打开会话</Link>
      {task && <Link to={'/runs/' + task.id}>执行详情</Link>}
    </div>}
  </section>
}
