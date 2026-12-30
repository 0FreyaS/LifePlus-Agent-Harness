"""Narrow vetoes only where a shared route has independent development evidence."""
from collections import Counter, defaultdict
from itertools import chain

from .panel_cases import tasks
from .panel_policy import ARMS, Controller, Portfolio, round_inputs, route


def subroute(text):
    """No topic metadata or answer is used when applying a local override."""
    parent = route(text)
    if parent == "other":
        if "提醒" in text:
            return "ordinal"
        if "天气" in text or "预报" in text:
            return "control"
        return "detail"
    if parent == "save":
        return "mixed_save" if "商家" in text else "scope"
    if parent == "routes":
        if "天气" in text:
            return "receipt"
        return "chain" if "行程" in text else "endpoint"
    return parent


def refine(grades):
    """The input is limited to the first 14 waves, before the test split.

    A challenger must improve on the frozen parent on at least one observed
    validation item, have an independently observed audit success, and have
    no losses on either set. No imputation of unobserved outcomes.
    """
    questions = {q.key: q for i in range(14) for q in tasks(i)}
    if set(grades) != set(questions):
        raise ValueError("Use only the complete development matrix")
    bank = Portfolio.from_seed(chain(tasks(0), tasks(1)),
                               {k: v["base"] for k, v in grades.items() if k.startswith("seed/")})
    agent = Controller(bank)
    for i in range(4):
        agent.update(*round_inputs(i), lambda k, a: grades[k][a])
    parents = agent.freeze()
    evidence = defaultdict(Counter)
    for event in agent.history:
        for key in event["used"]:
            text = questions[key].request
            group = route(text)
            topic = subroute(text)
            if topic == group:
                continue
            trace = event["routes"][group]
            split = key.split("/")[0]
            # The controller actually read these prompts, not all five.
            observed = [trace["parent"]] + (trace["order"] if split == "choose" else [trace["tentative"]])
            incumbent = parents[group]
            if incumbent not in observed:
                continue
            for candidate in observed:
                if candidate == incumbent:
                    continue
                before, after = grades[key][incumbent], grades[key][candidate]
                if before in ("-", "?") or after in ("-", "?"):
                    raise ValueError("Incomplete comparison")
                counts = evidence[group, topic, candidate]
                counts[split] += 1
                counts[split+"_pass"] += after == "P"
                counts[split+"_gain"] += after == "P" and before != "P"
                counts[split+"_loss"] += after != "P" and before == "P"
    qualified = defaultdict(list)
    for (group, topic, candidate), n in evidence.items():
        if (n["choose"] >= 2 and n["audit"] >= 2 and n["choose_gain"] and n["audit_pass"]
                and not n["choose_loss"] and not n["audit_loss"]):
            qualified[topic].append((group, candidate, n))
    patches = {}
    for topic, options in qualified.items():
        group, candidate, counts = max(options, key=lambda r: (
            r[2]["choose_gain"] + r[2]["audit_gain"], r[2]["choose"] + r[2]["audit"], -ARMS.index(r[1])))
        patches[topic] = dict(parent=parents[group], candidate=candidate, evidence=dict(counts))
    return bank, patches
