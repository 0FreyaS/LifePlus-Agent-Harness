"""Exploratory exclusion-clause sensitivity, never used for training or selection.

Do not change V2 scores or prompt choices. Recheck the affirmative clause only
when the negation explicitly excludes another object. Fail closed on ambiguous
references and mixed statements. This is not an independent semantic oracle.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from car_agent.task_planning import GoalPlan
from .memory_semantics import ALL, ONE, ROUTE, SAVE, SHOP, SONG, WEATHER, normalize
from .panel_report import ARMS, MODELS, WAVES, audit, decode, paired, policies, saved_plan, tasks

NEGATED_SAVE = re.compile(r"^(?:并且|同时|也|但|且|请|并|其余|其他|其它)*(?:不要|无需|无须|不必|不用|不能|不得|禁止|勿|别|不)"
                          r"(?:再|另行|另外|单独|重复)?(?:" + SAVE + r"|复制|另存)")
OBJECTS = dict(music=SONG, local_life=SHOP, navigation=ROUTE, weather=WEATHER,
               reminders="提醒", itineraries="行程")


def disjoint(case, clause):
    """Only an explicit non-target can qualify. No deleting a conflicting instruction."""
    if not NEGATED_SAVE.match(clause):
        return False
    body = NEGATED_SAVE.sub("", clause, count=1)
    if re.search(r"除非|但是|改为|只|又|再|另存|或者|和|及|同时|以及|取消|删除|改动|替换|[、/]", body):
        return False
    if re.search(SAVE + r"|复制|新建|第[一二三四五0-9]|上述|前者|后者|这份|该项|所选", body):
        return False
    # Restricted stand-alone remainder clauses, never an arbitrary suffix.
    if re.fullmatch(r"(?:其余|其他|其它|剩余)(?:的)?(?:条目|内容|项目|结果|记录|项|部分)?", body):
        return True
    path = case.gold.tasks[-1].bind_slots.get("details")
    if not path:
        return False
    source_id, field = path.split(".", 1)
    source = next(t for t in case.gold.tasks if t.id == source_id)
    kind = source.domain
    if kind == "planning":
        kind = "reminders" if "提醒" in source.query else "itineraries"
    objects = {label for label, pattern in OBJECTS.items() if re.search(pattern, body)}
    # Do not confuse a mention of the destination itinerary with a different source.
    if re.search(r"(?:到|入|进|为)新?行程|新行程", body):
        return False
    if len(objects) == 1 and kind not in objects:
        return True
    if objects - {kind}:
        return False
    if field == "selected":
        return bool(re.search(ALL + "|列表|清单", body)) and not re.search(ONE, body)
    if field == "result" and kind == "music":
        return bool(re.search(ONE, body)) and not re.search(ALL, body)
    return False


def reconsider(case, plan):
    """Do not replace a failure by a pass without a full fresh V2 check."""
    copied = plan.model_copy(deep=True)
    matched = [t for t in copied.tasks if "details" in t.bind_slots]
    if len(matched) != 1:
        return False
    task = matched[0]
    clauses = re.split(r"[,;。!?]", normalize(task.query))
    kept = [c for c in clauses if not disjoint(case, c)]
    if not kept or len(kept) == len(clauses):
        return False
    task.query = "，".join(kept)
    return case.grade(copied.model_dump_json()) == "pass"


def adjusted(card, changed):
    grades = decode(card)
    frozen = policies(grades)
    rows = []
    for i in range(14, WAVES):
        batch = list(tasks(i))
        for a, b in zip(batch[::2], batch[1::2]):
            if not all(set(grades.get(t.key, {})) == set(ARMS) for t in (a, b)):
                continue
            for t in (a, b):
                marks = grades[t.key].copy()
                for arm in changed.get(t.key, []):
                    if marks[arm] != "S":
                        raise ValueError("Invalid sensitivity reclassification")
                    marks[arm] = "P"
                rows.append((t, marks))
    return paired(rows, frozen)


def inspect(path):
    cards, _ = audit(path)
    folder = path.parent / "panel-plans"
    result = {}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        for model in MODELS:
            changed, counts = {}, Counter()
            for i in range(14, WAVES):
                for case in tasks(i):
                    for key, fp, digest in db.execute("SELECT id,fingerprint,answer_digest FROM panel_calls "
                                                     "WHERE id GLOB ? AND mark='S'", (f"{model}/{case.key}/*",)):
                        plan = GoalPlan.model_validate_json(saved_plan(folder, fp, digest))
                        if reconsider(case, plan):
                            changed.setdefault(case.key, []).append(key.split("/")[-1])
                            counts[case.key.split("/")[2]] += 1
            result[model] = dict(changed=changed, families=counts, adjusted=adjusted(cards[model], changed))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    print(json.dumps(inspect(parser.parse_args().journal), indent=2))
