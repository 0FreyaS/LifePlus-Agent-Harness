const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')
const source = fs.readFileSync(path.join(__dirname, '../src/plannerLearning.ts'), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } })
const generated = { exports: {} }
new Function('module', 'exports', compiled.outputText)(generated, generated.exports)
const { changeText, comparisonText, describeStep } = generated.exports

test('show paired gains, ties and losses using every archived order without filtering underperformance', () => {
  const { pairedScores } = generated.exports
  const { scores } = require('../src/practiceStudy.json')
  const primary = pairedScores(scores.diagnosed, scores.random_miss)
  assert.equal(primary.mean, 25.6875)
  assert.equal(primary.difference, 0.28125)
  assert.deepEqual([primary.wins, primary.ties, primary.losses], [3, 29, 0])
  assert.equal(pairedScores(scores.diagnosed, scores.grammar_with_scope).losses, 32)
  assert.throws(() => pairedScores([], []))
  assert.throws(() => pairedScores([1], [1, 2]))
})

test('prospective comparisons identify the issued version and the separate retry', () => {
  assert.match(comparisonText({ kind: 'shadow', version: 4, edit: 'id', outcome: 'agreed' }), /只观察.*v4.*ID.*一致/)
  assert.match(comparisonText({ kind: 'audit', version: 7, edit: 'name', outcome: 'conflicted' }), /定期复查.*v7.*名称.*冲突/)
})

test('explain counterexamples, version lineage and retirement separately', () => {
  assert.match(changeText({ event: 'rejected', reason: 'counterexample', guard: 'shape' }), /新反例.*错误结构/)
  assert.match(changeText({ event: 'promoted', wins: 2, parent: 5, version: 10 }), /2 个新会话.*v5 → v10/)
  assert.match(changeText({ event: 'retired', previous: 10, reason: 'execution_failed' }), /执行失败.*v10/)
  assert.match(changeText({ event: 'retired', previous: 5, reason: 'bad_case' }), /人工标注.*v5/)
  assert.match(changeText({ event: 'proposed', guard: 'source_cue', parents: [4, 8], support: 8 }), /v4 与 v8 迁移.*提出修复/)
  assert.match(changeText({ event: 'promoted', wins: 2, parents: [4, 8], parent: 8, version: 10 }), /迁移.*2 个新会话.*v10/)
})
test('the same invalid binding has distinct interpretations across retries', () => {
  assert.match(describeStep({ field: 'destination', edit: 'name' }), /终点.*名称/)
  assert.match(describeStep({ field: 'origin', edit: 'location' }), /起点.*坐标/)
  assert.match(describeStep({ field: 'poi_id' }), /商家详情/)
})

test('feedback comparisons include every order and keep gross changes distinct from net gains', () => {
  const { conditions, orders, slots, controls } = require('../src/feedbackStudy.json')
  for (const { scores, against } of Object.values(conditions)) {
    assert.equal(scores.adaptive.protected, controls * orders)
    assert.equal(scores.adaptive.errors, 0)
    for (const [method, pair] of Object.entries(against)) {
      assert.equal(pair.wins + pair.ties + pair.losses, orders)
      assert.equal(pair.gained - pair.lost, scores.adaptive.correct - scores[method].correct)
      assert.ok(scores[method].labels <= scores[method].requests && scores[method].requests <= orders * slots)
    }
  }
  assert.deepEqual(conditions.complete.scores.beam, conditions.complete.scores.adaptive)
  assert.equal(conditions.interrupted.against.beam.wins, 53)
  assert.ok(conditions.interrupted.against.reactive.lost > 0)
  assert.ok(conditions.random.against.reactive.losses > conditions.random.against.reactive.wins)
})

test('execution failure and uncertainty are visibly distinct from negative proposal evidence', () => {
  const { attributionText } = generated.exports
  assert.equal(attributionText({ signal: 'tool_failure', credit_delta: {} }), '工具作业失败 · 提案分不变')
  assert.match(attributionText({ signal: 'uncertain' }), /超出规则适用范围.*不变/)
  assert.match(attributionText({ signal: 'bad_case', credit_delta: { shape: -3 } }), /人工.*-3/)
  assert.match(attributionText({ signal: 'verified_pair', credit_delta: { cue: 1 } }), /用户表述.*\+1/)
  assert.equal(attributionText({}), '')
})

test('visible write conflicts are distinct from unverifiable claims', () => {
  assert.match(generated.exports.attributionText({ signal: 'write_mismatch', credit_delta: {} }), /审批或回执不一致.*不变/)
  assert.match(changeText({ event: 'retired', reason: 'write_mismatch', previous: 4 }), /保存核验不一致.*v4/)
})

test('unresolved contexts stay separate from periodic review and cleared gaps', () => {
  const { reviewText, attributionText } = generated.exports
  const info = { due: [4, 8], proof_gaps: [{ version: 4, unresolved: 3, contexts: 2 }] }
  assert.match(reviewText(info, 4), /3 次记录.*2 种来源.*不重复/)
  assert.match(reviewText(info, 8), /定期复查/)
  assert.equal(reviewText(info, 15), '')
  assert.match(attributionText({ signal: 'verified_pair', reviewed: 2 }), /覆盖 2 次/)
})
