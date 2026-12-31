from evaluations.memory_report import compare


def test_complete_pairs_only_and_reuse():
    first = dict(empty=("a", "binding"), all=("b", "pass"), unchecked=("b", "pass"), validated=("b", "pass"))
    other = dict(empty=("c", "pass"), all=("d", "pass"), unchecked=("e", "invalid"), validated=("e", "invalid"))
    result = compare([{"0": first, "1": other}, {"0": first, "1": {"empty": ("x", "pass")}}])
    assert result["items"] == result["excluded_items"] == 2
    assert result["arms"]["all"]["both_passed"] == 1
    assert result["arms"]["empty"]["validated_gains"] == result["arms"]["empty"]["validated_losses"] == 1
    assert result["arms"]["unchecked"]["same_prompt_share"] == 1
    assert result["arms"]["validated"]["errors"] == {"invalid": 1}


def test_whole_blocks_do_not_promote_partial_or_unknown_observations_to_ties():
    from evaluations.memory_report import ARMS, complete_blocks

    def pair(winner, other="binding"):
        return {side: {arm: (arm, "pass" if arm == winner else other) for arm in ARMS} for side in ("0", "1")}

    groups = {("0", "a"): pair("validated"), ("0", "b"): pair("empty"),
              ("1", "a"): pair("validated"), ("1", "b"): pair("validated"),
              ("2", "a"): pair("empty"),
              ("3", "a"): pair("empty", "unobserved"), ("3", "b"): pair("empty")}
    stats = complete_blocks(groups, ["a", "b"])
    assert stats["complete"] == stats["incomplete"] == 2
    assert stats["validated_vs"]["empty"]["passed"] == dict(wins=1, ties=1, losses=0, net=4, worst=0, best=4)
    assert stats["validated_vs"]["empty"]["both_passed"]["net"] == 2
    assert complete_blocks({}, ["a"])["validated_vs"]["empty"]["passed"]["best"] is None
