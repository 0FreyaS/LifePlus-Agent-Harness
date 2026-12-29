import { ChevronRight, Sprout } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { Interrupt } from './api'
import { candidateDetail, hintFor } from './learning'
import './CandidateList.css'

type Props = {
  card: Interrupt
  busy: boolean
  onPick: (index: number) => void
  chatMode?: string
  currentVersion?: number
}

export default function CandidateList({ card, busy, onPick, chatMode, currentVersion }: Props) {
  const suggestion = hintFor(card, currentVersion)
  const link = '/learning?mode=' + (chatMode === 'live' ? 'live' : 'demo') + '&domain=' + card.domain
  return <>
    <div className="candidate-list lp-choices">
      {card.candidates?.map((item, index) => {
        const hint = suggestion?.index === index + 1 ? suggestion : null
        const detail = candidateDetail(item)
        return <button type="button" disabled={busy} key={index}
          className={hint ? 'with-hint' : ''} onClick={() => onPick(index + 1)}>
          <span className="candidate-index">{index + 1}</span>
          <span>
            <strong>{String(item.name || item.title || '候选结果')}</strong>
            {detail && <small>{detail}</small>}
            {hint && <span className="lp-reason"><Sprout size={14} />符合你的偏好 · {hint.reason}</span>}
          </span>
          <ChevronRight size={16} />
        </button>
      })}
    </div>
    {chatMode && card.learning && <Link className="lp-explanation" to={link}>
      <Sprout size={14} />{suggestion ? '查看推荐依据' : '查看偏好学习进度'}<ChevronRight size={13} />
    </Link>}
  </>
}
