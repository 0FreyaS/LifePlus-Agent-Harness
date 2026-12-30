"""Rebuild aggregate evidence from a read-only journal. No network or model output."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from hashlib import sha256
from math import ceil
from pathlib import Path
import sqlite3

from .learning_openai import matched_models, summarize
from .memory_policy import FAMILIES, Learner
from .memory_run import MODELS, NANO, phase_spec

ARMS = ("empty", "all", "unchecked", "validated")


def check_read_only_protocol(db):
    # V1 is pinned to commit 1064dce. Live continuation still requires exact current sources.
    stored = db.execute("SELECT spec FROM memory_protocol").fetchall()
    v1 = "a27d1f3350cfa224c385dcbfbd2ce86e31387f82bcf3d0cdb76850a9a2976437"
    if len(stored) != 1 or (stored[0][0] != phase_spec() and sha256(stored[0][0].encode()).hexdigest() != v1):
        raise ValueError("Memory protocol mismatch")
    return "v1" if sha256(stored[0][0].encode()).hexdigest() == v1 else "v2"


def usage(rows):
    missing = [r for r in rows if r["usage"].get("status") == "unknown_reserved"]
    rows = [r for r in rows if r["usage"].get("status") != "unknown_reserved"]
    times = sorted(r["usage"]["elapsed_ms"] for r in rows)
    return dict(calls=len(times), unknown_calls=len(missing),
                unknown_max_usd=sum(r["usage"]["high"] for r in missing)/NANO,
                tokens={k: sum(r["usage"][k] for r in rows)
                        for k in ("input", "output", "cached", "reasoning", "total")},
                unknown_cache_writes=sum(r["usage"]["written"] is None for r in rows),
                elapsed_ms={f"p{p}": times[ceil(len(times)*p/100)-1] for p in (50, 95)} if times else {},
                estimate_usd=[sum(r["usage"][k] for r in rows)/NANO for k in ("low", "high")])


def complete_pair(pair):
    return all(set(pair.get(i, {})) == set(ARMS)
               and all(v != "unobserved" for _, v in pair[i].values()) for i in ("0", "1"))


def compare(pairs):
    complete = [pair for pair in pairs if complete_pair(pair)]
    items = [pair[i] for pair in complete for i in ("0", "1")]
    result = {}
    for arm in ARMS:
        gained = lost = same = 0
        errors = Counter()
        for item in items:
            ref, candidate = item[arm], item["validated"]
            gained += ref[1] != "pass" and candidate[1] == "pass"
            lost += ref[1] == "pass" and candidate[1] != "pass"
            same += ref[0] == candidate[0]
            if ref[1] != "pass":
                errors[ref[1]] += 1
        unknown = errors.pop("unknown", 0)
        result[arm] = dict(passed=len(items) - sum(errors.values()) - unknown, errors=errors, unknown=unknown,
                           both_passed=sum(all(p[i][arm][1] == "pass" for i in ("0", "1")) for p in complete))
        if arm != "validated":
            result[arm].update(validated_gains=gained, validated_losses=lost, same_prompt=same,
                               same_prompt_share=same / len(items) if items else None)
    return dict(complete_pairs=len(complete), items=len(items), incomplete_pairs=len(pairs)-len(complete),
                excluded_items=sum(map(len, pairs))-len(items), arms=result)


def complete_blocks(pairs, families):
    """Secondary sensitivity check. Count each full template rotation once."""
    by_block = defaultdict(list)
    for (index, family), pair in pairs.items():
        if family in families:
            by_block[index].append(pair)
    blocks = [compare(block) for block in by_block.values()
              if len(block) == len(families) and all(complete_pair(p) for p in block)]

    def describe(deltas):
        return dict(wins=sum(d > 0 for d in deltas), ties=deltas.count(0), losses=sum(d < 0 for d in deltas),
                    net=sum(deltas), worst=min(deltas, default=None), best=max(deltas, default=None))

    effects = {}
    for arm in ARMS:
        if arm != "validated":
            effects[arm] = {metric: describe([b["arms"]["validated"][metric] - b["arms"][arm][metric]
                                              for b in blocks]) for metric in ("passed", "both_passed")}
    return dict(complete=len(blocks), incomplete=len(by_block) - len(blocks),
                pairs_per_block=len(families), validated_vs=effects)


def memory(rows, *, with_usage=True):
    pairs = defaultdict(lambda: defaultdict(dict))
    by_split = defaultdict(list)
    feedback = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        _, model, split, index, family, side, _ = row["id"].split("/")
        by_split[split].append(row)
        for arm in row["score"]["arms"]:
            verdict = row["score"]["verdict"]
            if split == "final":
                item = pairs[index, family][side]
                if arm in item or arm not in ARMS:
                    raise ValueError("Duplicate or invalid arm")
                item[arm] = row["id"], verdict
            else:
                feedback[split, int(index)][arm][f"{split}/{index}/{family}/{side}"] = verdict == "pass"
    learner = Learner()
    for index in range(3):
        teach = feedback["teach", index]["current"]
        check = feedback["check", index]
        if len(teach) < 12 or len(check) < 3 or any(len(v) < 12 for v in check.values()):
            if pairs:
                raise ValueError("Final before complete validation")
            break
        learner.teach(teach)
        learner.validate(check)
    groups = {"seen": FAMILIES[:6], "held_out": FAMILIES[6:], **{f: [f] for f in FAMILIES}}
    return dict(history=learner.history, usage={k: usage(v) for k, v in by_split.items()} if with_usage else None,
                blocks={key: complete_blocks(pairs, groups[key]) for key in ("seen", "held_out")},
                final={k: compare([v for (_, f), v in pairs.items() if f in families])
                       for k, families in groups.items()})


def report(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        config = json.loads(db.execute("SELECT spec FROM run").fetchone()[0])
        rows = [json.loads(x) for x, in db.execute("SELECT data FROM calls WHERE data IS NOT NULL ORDER BY rowid")]
        pending, reserve = db.execute("SELECT count(*),coalesce(sum(high),0) FROM calls WHERE data IS NULL").fetchone()
        phase = [r for r in rows if r["id"].startswith("memory/")]
        widths = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_waves'").fetchone():
            widths = dict(db.execute("SELECT id,width FROM memory_waves"))
        protocol = check_read_only_protocol(db) if phase else None
    original = [r for r in rows if not r["id"].startswith("memory/")]
    summary = summarize(original, live=True)
    summary["matched_models"] = matched_models(original, list(MODELS))
    schedule = defaultdict(list)
    for row in phase:
        if "/final/" in row["id"]:
            schedule[widths.get(row["id"], 1)].append(row)
    total = usage(rows)
    return dict(scope="synthetic_planning_no_execution", protocol=protocol, settled=total, pending=pending,
                upper_with_reserves_usd=(sum(r["usage"]["high"] for r in rows) + reserve)/NANO,
                reserved_usd=reserve/NANO, target_usd=config["target"]/NANO, cap_usd=config["cap"]/NANO,
                final_by_wave_width={width: usage(items) for width, items in schedule.items()},
                paired=summary, memory={m: memory([r for r in phase if r["id"].split("/")[1] == m])
                                        for m in MODELS})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    print(json.dumps(report(parser.parse_args().journal), ensure_ascii=False, indent=2))
