const assert = require('node:assert/strict')
const test = require('node:test')
const archive = require('../src/memoryStudy.json')

test('measured planning archive accounts for whole pairs and both directions of change', () => {
  assert.deepEqual(Object.keys(archive), ['gpt-5.6-luna', 'gpt-6.2-sol'])
  for (const { groups, examples, teaching } of Object.values(archive)) {
    assert.equal(Object.keys(groups).length, 10)
    for (const { pairs, changes, scores } of Object.values(groups)) {
      assert.ok(pairs > 0)
      for (const { passed, both_passed } of Object.values(scores)) {
        assert.ok(both_passed * 2 <= passed && passed <= pairs + both_passed)
      }
      for (const [control, directions] of Object.entries(changes)) {
        const row = scores[control]
        assert.equal(row.validated_gains - row.validated_losses, scores.validated.passed - row.passed)
        assert.ok(row.same_prompt + row.validated_gains + row.validated_losses <= pairs * 2)
        for (const [direction, count] of [['gain', row.validated_gains], ['loss', row.validated_losses]]) {
          const key = directions[direction]
          assert.equal(!!key, count > 0)
          if (!key) continue
          const { arms } = examples[key]
          assert.equal(arms.validated.verdict === 'pass', direction === 'gain')
          assert.equal(arms[control].verdict === 'pass', direction === 'loss')
          assert.ok(examples[key.slice(0, -1) + (key.endsWith('0') ? '1' : '0')])
          for (const arm of Object.values(arms)) {
            assert.ok(arm.examples.every(id => id.startsWith('teach/') && teaching[id]))
          }
        }
      }
    }
  }
})

test('proposal feedback is model-local and adoption never tolerates a validation regression', () => {
  for (const { rounds } of Object.values(archive)) {
    const priority = { nearest: 0, pair: 0, diverse: 0 }
    let current = 'empty'
    assert.equal(rounds.length, 3)
    for (const round of rounds) {
      assert.equal(round.order.length, 2)
      assert.deepEqual(Object.keys(round.proposals), round.order)
      for (const [name, { gained, lost }] of Object.entries(round.proposals)) {
        priority[name] += gained - 3 * lost
      }
      assert.deepEqual(priority, round.priority)
      if (round.accepted) {
        const winner = round.proposals[round.accepted]
        assert.ok(winner.gained > 0 && !winner.lost)
        current = round.accepted
      }
      assert.equal(current, round.current)
    }
  }
})
