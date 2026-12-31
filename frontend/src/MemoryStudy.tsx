import { useState } from 'react'
import { BookOpenCheck, GitCompare, GitPullRequest, ListFilter } from 'lucide-react'
import archive from './memoryStudy.json'


const rules: Record<string, string> = {
  nearest: '最近的一条失败', pair: '失败及其配对题', diverse: '跨题对检索',
  empty: '不加示例', all: '全部教学题中最近的一对',
}
const groups: Record<string, string> = {
  seen: '已见结构 · 新措辞', held_out: '未教学的组合结构',
  scope: '保存列表或单项', endpoint: '店名或坐标', receipt: '天气或路线回执',
  ordinal: '按序号取消提醒', source: '从两个检索中选来源', control: '等待成功或独立执行',
  two_sources: '组合 · 跨来源选中项', chain: '组合 · 选店、规划、存路线',
}
const verdicts: Record<string, string> = {
  pass: '通过', invalid: '格式或契约错误', count: '任务数不符', entity: '领域或词项不符',
  dependency: '依赖错误', binding: '绑定错误', value: '回执值不符',
}
const controls = { empty: '无示例', all: '全部教学题中取最近一对', unchecked: '直接采用末轮首选' }
type Control = keyof typeof controls
type Arm = Control | 'validated'
type Score = { passed: number; both_passed: number }
type Round = {
  teaching_failures: number; order: string[]; zero_priority_order: string[]
  proposals: Partial<Record<string, { gained: number; lost: number; examples: number }>>; priority: Record<string, number>
  current: string; accepted: string | null; bank: number
}
type Group = {
  pairs: number; excluded: number
  scores: { validated: Score } & Record<Control, Score & {
    validated_gains: number; validated_losses: number; same_prompt: number
  }>
  changes: Record<Control, { gain?: string; loss?: string }>
}
type Entry = { request: string; arms: Record<Arm, { examples: string[]; verdict: string; rule: string }> }
type Study = {
  observations: number; unknown: number; rounds: Round[]; groups: Record<string, Group>
  examples: Record<string, Entry>; teaching: Record<string, string>
}

function Proposals({ rounds }: { rounds: Round[] }) {
  const [position, setPosition] = useState(2)
  const round = rounds[position]
  return <section className="learn-box">
    <div className="learn-row">
      <h2><GitPullRequest size={17} />提案如何变化</h2>
      <div className="learn-modes" role="group" aria-label="验证轮次">
        {rounds.map((_, i) => <button key={i} aria-pressed={position === i}
          onClick={() => setPosition(i)}>第 {i + 1} 轮</button>)}
      </div>
    </div>
    <div aria-live="polite">
      <p>本轮 12 道教学题中有 {round.teaching_failures} 道失败。按上轮累计分选两个提案，各用 12 道新题和当前版本对照。</p>
      <div className="memory-order">
        {round.order.map((name, index) => {
          const { gained, lost, examples } = round.proposals[name]!
          return <div key={name}>
            <span className="memory-rank">{index + 1}</span>
            <div><strong>{rules[name]}</strong> · 每题 {examples / 12} 条<br />新增 {gained} · 丢失 {lost}</div>
            <span>累计 {round.priority[name]} 分</span>
          </div>
        })}
      </div>
      <div className="learn-state">
        <h3>{round.accepted ? '采用「' + rules[round.accepted] + '」' : '保留原策略「' + rules[round.current] + '」'}</h3>
        <p>当前版本保留 {round.bank} 条教学示例。必须新增正确且没有丢失才可替换。</p>
        <small>如果本轮开始时清零优先分，顺序会是 {round.zero_priority_order.map(k => rules[k]).join(' → ')}。只重算顺序，不推测未试提案的成绩。</small>
      </div>
    </div>
    <p className="planner-note">每新增一题加 1 分，每丢失一题扣 3 分。跨题对检索最多取两条失败，只有一对可用时取一条。被否决的提案也计入后续排序。同分时轮换起始顺序。</p>
  </section>
}

function Change({ id, data, control }: { id: string; data: Study; control: Control }) {
  const item = data.examples[id]
  const mate = data.examples[id.slice(0, -1) + (id.endsWith('0') ? '1' : '0')]
  return <div className="memory-change">
    <div className="memory-item">
      <small>当前题 · {id}</small><p>{item.request}</p>
      <small>对照 {verdicts[item.arms[control].verdict]}　→　验证版 {verdicts[item.arms.validated.verdict]}</small>
    </div>
    <div className="memory-item">
      <small>配对题</small><p>{mate.request}</p>
      <small>对照 {verdicts[mate.arms[control].verdict]}　→　验证版 {verdicts[mate.arms.validated.verdict]}</small>
    </div>
    {([control, 'validated'] as const).map(arm => {
      const { examples, rule } = item.arms[arm]
      return <div key={arm} className="memory-item">
        <strong>{arm === 'validated' ? '验证版' : '对照'} · {rules[rule]}</strong>
        {examples.length ? examples.map(k => <p key={k}>{data.teaching[k]}</p>) : <p>仅发送原题和规划要求。</p>}
      </div>
    })}
  </div>
}

function Comparison({ data, group, control }: { data: Study; group: Group; control: Control }) {
  const { gain, loss } = group.changes[control]
  const [selected, setSelected] = useState(gain ?? loss)
  const baseline = group.scores[control]
  const delta = baseline.validated_gains - baseline.validated_losses
  if (!group.pairs) return <p>这组没有完整题对，不能比较。</p>
  return <>
    <div className="study-pair" aria-live="polite">
      {(['validated', control] as const).map(arm => {
        const s = group.scores[arm]
        return <div key={arm}>
          <div className="learn-row"><span>{arm === 'validated' ? '验证版' : controls[arm]}</span>
            <strong>{s.both_passed} / {group.pairs}</strong>
          </div>
          <div className="study-bar" aria-hidden="true"><i style={{ width: s.both_passed * 100 / group.pairs + '%' }}/></div>
          <small>单题通过 {s.passed} / {group.pairs * 2}</small>
        </div>
      })}
    </div>
    <div className="learn-state" aria-live="polite">
      <h3>单题净变化 {delta > 0 ? '+' : ''}{delta} · 新增 {baseline.validated_gains}，丢失 {baseline.validated_losses}</h3>
      <p>有 {baseline.same_prompt} / {group.pairs * 2} 题使用完全相同的提示，共用一次回答。排除 {group.excluded} 条未完成整对比较的样本。</p>
      {baseline.same_prompt === group.pairs * 2 && <small>两种条件在这组题上没有独立的回答可比较。</small>}
    </div>
    {selected && <section className="memory-diff">
      <div className="learn-row"><h3>复查差异</h3>
        <div className="learn-modes" role="group" aria-label="查看最早出现的差异">
          <button disabled={!gain} aria-pressed={selected === gain} onClick={() => setSelected(gain)}>首个新增</button>
          <button disabled={!loss} aria-pressed={selected === loss} onClick={() => setSelected(loss)}>首个丢失</button>
        </div>
      </div>
      <Change id={selected} data={data} control={control} />
    </section>}
  </>
}

export default function MemoryStudy() {
  const [model, setModel] = useState<keyof typeof archive>('gpt-5.6-luna')
  const [family, setFamily] = useState('seen')
  const [control, setControl] = useState<Control>('all')
  const data: Study = archive[model]
  return <div className="memory-study">
    <div className="learn-hero enabled">
      <div><div className="learn-hero-title"><BookOpenCheck size={18} />v1 规划实测 · 结构和绑定通过，不等于语义正确</div>
        <p>v1 漏检了 2,096 个刻意构造的文字冲突。未保存模型原文，无法用 v2 重评。本模型记录了 {data.observations.toLocaleString('zh-CN')} 次有用量的真实规划请求，题目和回执由本地合成。{data.unknown > 0 && '另有 ' + data.unknown + ' 次请求缺少用量，相关题对已排除。'}页面只读，不调用模型或更改个人策略。</p>
      </div>
      <div className="learn-modes" role="group" aria-label="实测模型">
        <button aria-pressed={model === 'gpt-5.6-luna'} onClick={() => setModel('gpt-5.6-luna')}>5.6 Luna</button>
        <button aria-pressed={model === 'gpt-6.2-sol'} onClick={() => setModel('gpt-6.2-sol')}>6.2 Sol</button>
      </div>
    </div>
    <div className="learn-grid planner-grid study-grid">
      <Proposals rounds={data.rounds} />
      <section className="learn-box">
        <h2><GitCompare size={17} />冻结后，两题都通过的有几对？</h2>
        <div className="memory-filter">
          <label><ListFilter size={14}/>题型<select value={family} onChange={e => setFamily(e.target.value)}>
            {Object.entries(groups).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select></label>
          <label>对照策略<select value={control} onChange={e => setControl(e.target.value as Control)}>
            {Object.entries(controls).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select></label>
        </div>
        <Comparison key={[model, family, control].join('/')} data={data} group={data.groups[family]} control={control} />
      </section>
    </div>
    <p className="planner-note">两种模型的验证版均与末轮首选共用全部提示，无法识别验证环节的独立收益。配对题复用句式，不能推断真实用户任务的完成率。模型回答不进入示例库，只使用经宿主核验的教学参考计划。</p>
  </div>
}
