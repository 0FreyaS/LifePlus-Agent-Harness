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
