import { useState } from 'react'
import { GitCompare, ListChecks, Microscope } from 'lucide-react'
import study from './practiceStudy.json'
import { pairedScores } from './plannerLearning'
import './PracticeStudy.css'

const controls = {
  random_miss: ['在漏修中随机选题', '同样排除已覆盖和没有容量的题型。这个对照可以单独检查排序是否有用。'],
  prior_ranking: ['旧版选题排序', '旧版把撤回前的样本当作支持。新版只看撤回后的有效证据，并计入更高的重学门槛。'],
  random_topic: ['随机选题型', '每轮随机选一个还没练过的题型，连续提供 4 个新样例。可能重复练习已经会的技能。'],
  continuous: ['连续随机练习', '逐题随机，跨批次保留所有合法教学证据，不按每轮的得分筛选策略。'],
  random_examples: ['按批随机练习', '每批 4 道题分别随机选择，沿用与自主选题相同的验证门槛。'],
  initial: ['不再练习', '保留最初 23 次经验，无额外练习。这里比较的是增加练习后的总体变化。'],
  grammar_with_scope: ['手写规则与范围检查', '手写规则覆盖了全部正例。这批模板不能证明学习优于手写规则。'],
}
type Control = keyof typeof controls
const signed = (n: number) => n > 0 ? '+' + n : String(n)

export default function PracticeStudy() {
  const [control, setControl] = useState<Control>('random_miss')
  const [selected, setSelected] = useState(0)
  const current = study.scores.diagnosed
  const baseline = study.scores[control]
  const stats = pairedScores(current, baseline)
  const extra = stats.changes[selected]
  const category = (n: number) => n > 0 ? 'win' : n < 0 ? 'loss' : 'tie'
  const firstDifference = stats.changes.findIndex(n => n !== 0)

  return <>
    <div className="learn-hero enabled study-heading">
      <div>
        <div className="learn-hero-title"><Microscope size={18} />下一轮，哪些错误值得再练？</div>
        <p>系统先找漏修，再估算还差多少条新证据。4 轮共 {study.practice} 道练习。只有通过新题验证，且没有丢失原本正确的修复，才保留改动。</p>
      </div>
      <span className="learn-chip">合成实验归档</span>
    </div>
    <div className="learn-grid planner-grid study-grid">
      <section className="learn-box">
        <h2><GitCompare size={17} />选择对照</h2>
        <select aria-label="对照策略" value={control} onChange={e => setControl(e.target.value as Control)}>
          {(Object.keys(controls) as Control[]).map(key => <option key={key} value={key}>{controls[key][0]}</option>)}
        </select>
        <p>{controls[control][1]}</p>
        <div className="study-pair" aria-live="polite">
          {[[stats.mean, '自主选题'], [stats.baseline, controls[control][0]]].map(([value, label]) =>
            <div key={label}>
              <div className="learn-row"><span>{label}</span><strong>{Number(value).toFixed(2)} <small>/ {study.repairable}</small></strong></div>
              <div className="study-bar"><i style={{ width: Number(value) * 100 / study.repairable + '%' }} /></div>
            </div>)}
        </div>
        <small>每组平均直接修对的计划数量。每组另有 {study.controls} 个保护样例。自主选题共错改 {study.errors} 次。</small>
      </section>
      <section className="learn-box">
        <div className="learn-row"><h2><ListChecks size={17} />逐组对照</h2>
          {firstDifference >= 0 && <button className="learn-text" onClick={() => setSelected(firstDifference)}>定位首个差异</button>}
        </div>
        <p aria-live="polite">自主选题在 {stats.wins} 组修对更多，{stats.ties} 组持平，{stats.losses} 组更少。</p>
        <div className="study-cells" role="group" aria-label="按经验顺序查看修对数量的差值">
          {stats.changes.map((delta, i) =>
            <button key={i} className={category(delta)} aria-pressed={selected === i} onClick={() => setSelected(i)}
              aria-label={'种子 ' + (study.first + i) + '，差值 ' + signed(delta)}>{signed(delta)}</button>)}
        </div>
        <div className="learn-state" aria-live="polite">
          <strong>种子 {study.first + selected} · {extra ? '相差 ' + Math.abs(extra) + ' 个' : '持平'}</strong>
          <p>自主选题 {current[selected]} 个，{controls[control][0]} {baseline[selected]} 个。</p>
        </div>
      </section>
    </div>
    <p className="planner-note">每格是一种初始经验顺序，数值为自主选题减去对照的正确数。各组复用任务模板，无法据此推断线上收益。切换对照只读取归档，不调用模型或更新个人策略。</p>
  </>
}
