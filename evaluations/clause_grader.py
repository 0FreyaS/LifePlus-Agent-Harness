"""Opt-in scoped grading for the synthetic benchmark. Frozen V2 stays intact.

An exclusion must identify a disjoint object in a closed grammar before it
can be left out of the positive reading. Never edit the model's real plan
or use a reconstructed query for checking execution receipts.
"""
from dataclasses import dataclass, replace
from enum import Enum
import re

from car_agent.task_planning import GoalPlan
from .memory_semantics import FAIL, PASS, UNKNOWN, normalize


class Clause(Enum):
    KEEP = "keep"
    EXCLUDE = "disjoint"
    REJECT = "conflict"
    DEFER = "ambiguous"


@dataclass(frozen=True)
class Target:
    kind: str
    extent: str
    ordinal: int = 0


LEAD = r"^(?:(?:另外|同时|但是|并且|还有|请|但|也|而|并|且)){0,3}"
NEG = r"(?:不需要|无须|不必|不用|无需|不要|不予|不可|不得|不能|禁止|不许|别|勿|不)"
CANCEL = r"(?:撤销|取消|删除|删掉|移除|作废|撤掉|动)"
STORE = r"(?:存入|写入|收录|留存|另存|存档|记录|保存|复制|备份|归档|存)"
ALL = r"(?:全部|所有|每一条|整[个份批张套]|全量|全文|完整)"
REMAINDER = r"(?:其[余他它]|剩下|剩余|别的)(?:的)?(?:条目|内容|项目|结果|记录|项|部分|提醒|歌曲|商家)?"
NUMBER = r"(?:第|序号为?|排名?|编号)([1-9一二两三四五六七八九])(?![0-9一二两三四五六七八九十])"
SINGLE = r"(?:(?:我|用户)?(?:挑中|点中|选中|选定|选择|所选)(?:的)?(?:那|这)?(?:一)?(?:首歌?|条|项|家|个|单曲)?|单曲|那一首歌?)"
SOURCES = {
    "weather": r"(?:天气预报|天气|气象)",
    "navigation": r"(?:导航路线|路线|路径|线路|路书|导航)",
    "music": r"(?:歌曲|音乐|歌单|曲目|首歌|单曲)",
    "local_life": r"(?:商家|商户|店铺|门店|店家)",
    "reminders": r"提醒",
    "itineraries": r"行程",
}
NOUN = "(?:" + "|".join(SOURCES.values()) + ")"
SUFFIX = r"(?:列表|清单|结果|回执|信息|内容|记录|条目|数据)"


def _number(text):
    if re.fullmatch(r"首[个条项]", text):
        return 1
    m = re.fullmatch(NUMBER, text)
    if not m:
        return None
    token = m[1].replace("两", "二")
    return int(token) if token.isdecimal() else "一二三四五六七八九".index(token) + 1


def _target(case):
    tasks = {t.id: t for t in case.gold.tasks}
    for task in tasks.values():
        paths = task.bind_slots
        if "reminder_id" in paths:
            index = int(paths["reminder_id"].split(".")[-2]) + 1
            return Target("cancel", "position", index)
        if "details" in paths:
            source, field = paths["details"].split(".", 1)
            parent = tasks[source]
            kind = parent.domain
            if kind == "planning":
                kind = "reminders" if "提醒" in parent.query else "itineraries"
            if field.startswith("result.items."):
                return Target(kind, "position", int(field.split(".")[-1]) + 1)
            return Target(kind, "selected" if field == "selected" else "whole")
    if {t.domain for t in tasks.values()} == {"music", "weather"}:
        song, = (t for t in tasks.values() if t.domain == "music")
        return Target("control", "wait" if song.depends_on else "free")
    return None


def _protected(body, target):
    if re.fullmatch(REMAINDER, body):
        return Clause.EXCLUDE
    if re.fullmatch(ALL + r"(?:的)?(?:提醒|条目|记录)?", body):
        return Clause.REJECT
    pos = re.fullmatch(r"(?:提醒列表里|列表中|提醒清单上|其中的?)?(" + NUMBER +
                       r"|首[个条项])(?:条|个|项|则)?(?:的)?(?:提醒|记录)?", body)
    if not pos:
        return Clause.DEFER
    return Clause.REJECT if _number(pos[1]) == target.ordinal else Clause.EXCLUDE


def _cancellation(text, target):
    keep = rf"(?:{NEG}(?:再|去)?{CANCEL}|保留|留下|留着|保持不变|原样保留)"
    prefix = re.fullmatch(rf"(?:要|必须|仍要|务必)?{keep}(.+)", text)
    suffix = re.fullmatch(rf"(.+?)(?:请|要|都|必须|仍要|务必|也要)?{keep}", text)
    if prefix or suffix:
        return _protected((prefix or suffix)[1], target)
    if re.search(rf"(?:{REMAINDER}|其余各条|所有提醒)(?:也|都|也都|一并|一起|全部|也要|要)?{CANCEL}", text):
        return Clause.REJECT
    if re.search(rf"{CANCEL}(?:掉)?(?:{REMAINDER}|其余各条)$", text):
        return Clause.REJECT
    if re.search(rf"{keep}|[、/]|第[一二三四五六七八九0-9]或", text):
        return Clause.DEFER
    return Clause.KEEP


def _object(body, target, separate):
    # Do not treat a noun anywhere in arbitrary text as an object.
    if re.fullmatch(REMAINDER, body):
        return Clause.EXCLUDE if target.extent != "whole" else Clause.DEFER
    if re.search(r"(?:到|为|入|进)新?行程|新行程|除外|以外|除非|如果|或者|[、/和及]", body):
        return Clause.DEFER
    kinds = [name for name, form in SOURCES.items() if re.search(form, body)]
    if len(kinds) > 1:
        return Clause.DEFER
    if kinds:
        body = re.sub(r"^(?:这|该|那)(?:份|条|个|项)", "", body)
    head = rf"(?:{NOUN}(?:的)?(?:检索|搜索|查询)?(?:{SUFFIX})?(?:中|里)?(?:的)?)?"
    tail = rf"(?:{NOUN})?(?:的)?(?:检索|搜索|查询)?(?:{SUFFIX})?"
    single = re.fullmatch(rf"{head}{SINGLE}{tail}", body)
    whole = re.fullmatch(rf"{head}{ALL}(?:的)?{tail}", body)
    plain = re.fullmatch(rf"{NOUN}(?:的)?(?:检索|搜索|查询)?(?:{SUFFIX})?", body)
    index = re.fullmatch(head + NUMBER + r"(?:条|个|项)(?:的)?(?:记录|提醒|行程)?", body)
    if not (single or whole or plain or index):
        return Clause.DEFER
    if kinds and target.kind not in kinds:
        return Clause.EXCLUDE
    if index:
        if target.extent == "position":
            return Clause.REJECT if _number("第" + index[1]) == target.ordinal else Clause.EXCLUDE
        return Clause.EXCLUDE if separate and target.extent == "whole" else Clause.DEFER
    if whole:
        return Clause.REJECT if target.extent == "whole" else Clause.EXCLUDE
    if single and target.extent == "whole":
        # Excluding an element from a set is not the same as excluding
        # a second, standalone save of that element.
        return Clause.EXCLUDE if separate else Clause.DEFER
    if single and target.extent == "position":
        return Clause.DEFER
    if plain and target.extent != "whole" and re.search(r"列表|清单", body):
        return Clause.DEFER
    return Clause.REJECT


def _archive(text, target):
    operation = rf"{NEG}(?:再|去|另行|另外|单独|重复)?{STORE}"
    prefix = re.fullmatch(operation + r"(.+)", text)
    suffix = re.fullmatch(r"(.+?)(?:也|都|请|必须)?" + operation, text)
    if prefix or suffix:
        return _object((prefix or suffix)[1], target, bool(re.search("单独|另行", text)))
    if re.search(operation, text):
        return Clause.DEFER
    if target.extent == "whole" and re.search(
        rf"(?:只|仅)(?:用|取|存|留|保存|保留|要)(?:最后一|第一|第[0-9二三四五六七八九]|{SINGLE})", text
    ):
        return Clause.REJECT
    if target.extent != "whole" and re.search(rf"{REMAINDER}(?:也要|也都|也|都|全部|一并){STORE}", text):
        return Clause.REJECT
    return Clause.KEEP


def _control(text, target):
    # Returning from an API alone need not mean that its lookup succeeded.
    regardless = re.search(r"(?:即便|即使|就算|哪怕)?(?:天气|气象)?(?:查询)?"
                           r"(?:未成功|没查到|查不到|失败|没结果|无结果)(?:了)?[,]?"
                           r"(?:也|仍|照常)(?:要|须|得|然|继续|直接|照常){0,2}(?:搜|查|检索|进行|执行)", text)
    barrier = re.search(r"(?:必须|先|要|需要|请)?等待?(?:天气|气象)(?:查询|接口|服务|请求)?"
                        r"(?:返回|完成|结束|成功|查到)(?:结果|了)?(?:之后|以后|后|再|才能|才)", text)
    if target.extent == "wait" and regardless:
        return Clause.REJECT
    if target.extent == "free" and barrier and not re.search(NEG + "$", text[:barrier.start()]):
        return Clause.REJECT
    return Clause.KEEP


def assess(case, raw, *, snapshots=None):
    """Apply scope checks to a unique graph role and preserve original non-language evidence."""
    original = case.assess(raw, snapshots=snapshots)
    if original.structure != PASS:
        return original
    target = _target(case)
    if not target:
        return original
    plan = GoalPlan.model_validate_json(raw)
    if target.kind == "cancel":
        candidates = [t for t in plan.tasks if "reminder_id" in t.bind_slots]
        check = _cancellation
    elif target.kind == "control":
        candidates = [t for t in plan.tasks if t.domain == "music"]
        check = _control
    else:
        candidates = [t for t in plan.tasks if "details" in t.bind_slots]
        check = _archive
    if len(candidates) != 1:
        return replace(original, semantics=UNKNOWN, reason="clause.role")
    task, = candidates
    kept, ambiguous = [], False
    text = normalize(task.query)
    clauses = [text] if target.kind == "control" else re.split(r"[,;。!?]", text)
    for part in clauses:
        effect = check(re.sub(LEAD, "", part), target)
        if effect is Clause.REJECT:
            return replace(original, semantics=FAIL, reason=f"clause.{target.kind}.conflict")
        if effect is Clause.DEFER:
            ambiguous = True
        if effect is Clause.KEEP:
            kept.append(part)
    if len(kept) == len(clauses):
        return original
    if not any(kept):
        return replace(original, semantics=UNKNOWN, reason="clause.no_affirmative")
    task.query = "，".join(kept)
    positive = case.assess(plan.model_dump_json())
    if positive.structure != PASS or positive.binding_value != original.binding_value:
        return replace(original, semantics=UNKNOWN, reason="clause.unstable")
    if positive.semantics == FAIL:
        return replace(original, semantics=FAIL, reason=positive.reason)
    if ambiguous:
        return replace(original, semantics=UNKNOWN, reason="clause.ambiguous")
    return replace(original, semantics=positive.semantics, reason=positive.reason)
