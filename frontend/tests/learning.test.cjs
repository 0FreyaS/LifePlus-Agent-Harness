const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')

const source = fs.readFileSync(path.join(__dirname, '../src/learning.ts'), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } })
const generated = { exports: {} }
new Function('module', 'exports', compiled.outputText)(generated, generated.exports)
const { candidateDetail, describeChange, hintFor, isDemoSelection, demoQuery } = generated.exports

test('venue ambiguity preserves its category and does not imply a negative observation', () => {
  const { contrastText } = generated.exports
  assert.equal(contrastText(), '')
  assert.equal(contrastText(['咖啡店 · 距离最近', '咖啡店 · 评分最高']), '咖啡店的「距离最近」、「评分最高」')
  assert.equal(contrastText(['咖啡店 · 评分最高']), '咖啡店的「评分最高」')
  assert.deepEqual(describeChange({ event: 'rejected', reason: 'indistinguishable' }),
    ['暂缓判断', '现有记录仍不足以区分偏好，未提高下次验证门槛'])
})

test('unprompted checks stay distinct from early examples, exposed choices and excluded observations', () => {
  const { describeChoice } = generated.exports
  assert.equal(describeChoice({ blind_match: null }), '未推荐')
  assert.equal(describeChoice({ blind_match: null, partial_check: true }), '无提示 · 仍需区分')
  assert.equal(describeChoice({ excluded: true, partial_check: true }), '已排除')
  assert.equal(describeChoice({ shown: 3 }), '推荐第 3 项')
  assert.equal(describeChoice({ blind_match: false }), '无提示 · 偏离')
  assert.equal(describeChoice({ blind_match: true }), '无提示 · 一致')
  assert.equal(describeChoice({ excluded: true, blind_match: true }), '已排除')
})

const suggestion = { index: 2, reason: '现场版', version: 7 }
const card = { kind: 'selection', candidates: [{ name: '原版' }, { name: '现场版' }], domain: 'music',
  learning: { version: 7, suggestion } }

test('label a single earned suggestion without modifying the tool order', () => {
  const original = structuredClone(card)
  assert.deepEqual(hintFor(card), suggestion)
  assert.deepEqual(card, original)
  for (const override of [{ kind: 'approval' }, { field: 'origin' }, { expired: true }, { learning: null },
    { learning: { version: 8, suggestion } }, { candidates: [] }]) {
    assert.equal(hintFor({ ...card, ...override }), null)
  }
  for (const index of [0, 3, NaN, 1.5, '2']) {
    assert.equal(hintFor({ ...card, learning: { version: 7, suggestion: { ...suggestion, index } } }), null)
  }
})

test('a pending exercise drops a revoked suggestion without replacing the choice card', () => {
  const original = structuredClone(card)
  assert.deepEqual(hintFor(card, 7), suggestion)
  for (const version of [0, 6, 8]) assert.equal(hintFor(card, version), null)
  assert.deepEqual(card, original)
})

test('the exercise only answers selection cards tied to the newly issued demo session and domain', () => {
  const task = { mode: 'demo', status: 'waiting_user', session_id: 'new', domain: 'music', interrupt: card }
  assert.equal(isDemoSelection(task, 'music', 'new'), true)
  for (const override of [{ mode: 'live' }, { status: 'completed' }, { session_id: 'old' }, { domain: 'navigation' },
    { interrupt: { ...card, kind: 'approval' } }, { interrupt: { ...card, expired: true } },
    { interrupt: { ...card, domain: 'planning' } }, { interrupt: null }]) {
    assert.ok(!isDemoSelection({ ...task, ...override }, 'music', 'new'))
  }
  assert.notEqual(demoQuery('music', 0), demoQuery('music', 1))
  assert.equal(demoQuery('navigation', 0), demoQuery('navigation', 4))
})

test('display comparable venue attributes without fabricating missing data', () => {
  assert.equal(candidateDetail({ address: '西街', distance_m: 400, rating: 4.6, cost: 28 }), '西街 · 400 米 · 4.6 分 · 28 元/人')
  assert.equal(candidateDetail({ distance_m: -3, rating: 9.9, cost: null }), '')
  assert.equal(candidateDetail({ singer: '演示歌手', cost: 'unknown' }), '演示歌手')
})

test('tell rejection, automatic drift rollback and user rollback apart', () => {
  assert.match(describeChange({ event: 'rejected', reason: 'counterexample', next_support: 3 })[1], /新选择.*3/)
  assert.match(describeChange({ event: 'rejected', reason: 'regression', next_support: 4 })[1], /原有正确选择.*4/)
  assert.equal(describeChange({ event: 'reverted' })[0], '自动回退')
  assert.equal(describeChange({ event: 'rollback' })[0], '手动回退')
  assert.match(describeChange({ event: 'proposed', replaces: '现场版', support: 3 })[1], /现场版.*3 个新会话/)
  assert.match(describeChange({ event: 'promoted', replaces: '现场版', wins: 2, version: 11 })[1], /现场版.*2 .*v11/)
})
