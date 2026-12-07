"""端到端业务演练：图书车更正委托 → 版本复勘 → 资料馆导入。

这里用合成词把任务书的完整情节跑一遍，每一幕都带断言与中文记述，既被
``scripts/run_scenario.py`` 与 ``python -m synth_ime.cart demo`` 当作"真实业务
入口"的演示，也被 ``tests/test_commission_flow.py`` 当作集成测试。

时间、令牌、id 全部固定，保证可复现；每一幕使用独立工作目录，互不污染。
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
from typing import Callable, Dict, List, Optional

from . import seal
from .archive import (
    ArchiveDesk,
    JsonDoc,
    KIND_ACCEPTED,
    KIND_CORRECTED,
    KIND_RETURNED,
)
from .engine import Device, JsonStore
from .organize import (
    CommissionBook,
    CorrectionItem,
    OrganizerOffice,
    POLICY_LIVE,
    POLICY_LOCKED,
    build_coverage,
    device_fingerprint,
)

# -- 固定剧本常量（与 scripts/inspect_shared_word.py 的旧例一致：bra->ka） ----
DEMO_DAY = "2026-12-07"
NEXT_DAY = "2026-12-08"
T_MORNING = "2026-12-07T10:00:00"
T_REVIEW_11 = "2026-12-07T11:00:00"
T_REVIEW_1130 = "2026-12-07T11:30:00"
T_LATE = "2026-12-07T18:30:00"   # 已过 18:00 收件截止
T_NEXT_MORNING = "2026-12-08T09:00:00"
VALID_UNTIL_NEXT = "2026-12-08T18:00:00"
VALID_UNTIL_DAY1_END = "2026-12-07T23:59:59"

JIA_TOKEN = "j" * 64     # 来源甲：教 bra ka lo 与独有的 bra mi po
YI_TOKEN = "y" * 64       # 来源乙：教 bra ka zu（与甲共教 bra->ka）
BING_TOKEN = "c" * 64     # 新来源丙：甲、乙都走后才教 bra ka lo
CLIENT_TOKEN = "z" * 64   # 交车人·周师傅的签单令牌

CAT_LI = "cat-li"     # 李编目
CAT_WANG = "cat-wang"  # 王编目

#: C1 —— 两个人都贡献的同词 bra->ka，更正为 kaq（题目核心那条）。
C1 = CorrectionItem("C1", "bra", "ka", "kaq", note="甲、乙两人共教的同词")
#: C2 —— 只有甲一个来源支持的 bra->mi，更正为 miq（用于对照来源交还后的分化）。
C2 = CorrectionItem("C2", "bra", "mi", "miq", note="仅甲贡献的独有用法")


class World:
    """一幕戏的独立业务世界：真实设备 + 整理处簿 + 资料馆账本。"""

    def __init__(self, dirpath: str, key: bytes):
        self.dir = dirpath
        os.makedirs(dirpath, exist_ok=True)
        self.key = key
        self.device = Device(JsonStore(os.path.join(dirpath, "cart-device.json")))
        book = CommissionBook(JsonStore(os.path.join(dirpath, "office.json")))
        self.office = OrganizerOffice(self.device, book, key)
        doc = JsonDoc(JsonStore(os.path.join(dirpath, "archive.json")))
        self.desk = ArchiveDesk(doc, key)
        self.jia_mid = self.device.join(JIA_TOKEN)
        self.yi_mid = self.device.join(YI_TOKEN)
        self._seed()
        self.desk.roster.grant(CAT_LI, DEMO_DAY, name="李编目")
        self.desk.roster.grant(CAT_WANG, DEMO_DAY, name="王编目")

    def _seed(self) -> None:
        self.device.learn(JIA_TOKEN, ["bra ka lo", "bra mi po"])
        self.device.learn(YI_TOKEN, ["bra ka zu"])

    def coverage_text(self) -> str:
        cov = build_coverage(self.device)
        return json.dumps(
            {"(bra,ka)": cov.get(("bra", "ka"), {}), "(bra,mi)": cov.get(("bra", "mi"), {})},
            ensure_ascii=False, sort_keys=True,
        )


class Act:
    def __init__(self, slug: str, title: str):
        self.slug = slug
        self.title = title
        self.lines: List[str] = []
        self.failures: List[str] = []
        self.data: Dict[str, object] = {}

    def say(self, text: str = "") -> None:
        self.lines.append(text)

    def check(self, cond: bool, message: str) -> bool:
        if not cond:
            self.failures.append(message)
            self.lines.append("  ✗ 断言失败：" + message)
        else:
            self.lines.append("  ✓ " + message)
        return cond

    @property
    def ok(self) -> bool:
        return not self.failures


def _prepare(world: World, act: Act, *, at: str = T_MORNING, items=None,
             policy: str = POLICY_LIVE, commission_id: str,
             valid_until: str = VALID_UNTIL_NEXT, signed_at: Optional[str] = None,
             snapshot=None, import_snapshot: bool = True):
    """签委托 → 快照导入馆内 → 复勘，返回 (commission, snapshot, result)。"""
    items = list(items or [C1, C2])
    commission = world.office.sign_commission(
        client="交车人·周师傅",
        client_token=CLIENT_TOKEN,
        receipt_id="QS-20261207-001",
        items=items,
        shift_day=DEMO_DAY,
        valid_from="2026-12-07T08:00:00",
        valid_until=valid_until,
        signed_at=signed_at or at,
        policy=policy,
        commission_id=commission_id,
    )
    if snapshot is None:
        snapshot = world.office.snapshot(created_at=at)
    if import_snapshot:
        world.desk.catalog.import_snapshot(snapshot, imported_at=at)
    result = world.office.rereview(commission, reviewed_at=at, snapshot=snapshot)
    return commission, snapshot, result


# ---------------------------------------------------------------------------
# 各幕
# ---------------------------------------------------------------------------


def act1_baseline(root: str, key: bytes) -> Act:
    act = Act("act1-baseline", "第一幕｜两人共教的同词，委托两条，全部受理并在馆内生效")
    w = World(os.path.join(root, act.slug), key)
    act.say("材料种子（合成词旧例 bra->ka）：")
    act.say("  来源甲 %s 教：bra ka lo、bra mi po" % w.jia_mid)
    act.say("  来源乙 %s 教：bra ka zu" % w.yi_mid)
    act.say("  复勘前真实覆盖：" + w.coverage_text())
    act.check(w.device.counts_for("bra ").get("ka") == 2, "bra->ka 获甲、乙两个成员支持，合并计数为 2")

    c, _snap, r = _prepare(w, act, commission_id="CMM-ACT1-0001")
    act.data["commission_id"] = c.commission_id
    act.say("交车人签单：委托 %s（签单号 %s，策略 %s）" % (c.commission_id, c.receipt_id, c.policy))
    act.say("  客户端签认 HMAC：%s…；整理处公章封签：%s…" % (c.client_sig[:12], c.office_sig[:12]))
    for ri in r.items:
        act.say("  复勘 %s %s -> %s：%s（%s）" % (ri.item_id, ri.target, ri.corrected, ri.code, ri.reason))
    act.check(r.eligible_item_ids == ["C1", "C2"], "版本复勘判定 C1、C2 均仍属委托覆盖")
    act.check(r.verify(w.key) and w.office.verify_commission(c), "委托与复勘结果签名均可核对")

    out = w.desk.intake(c, r, CAT_LI, T_MORNING, revision_id="REV-20261207-ACT1-01")
    act.data["outcome"] = out.to_dict()
    act.say("李编目(%s)当日收件 → %s：%s" % (CAT_LI, out.code, out.message))
    act.check(out.ok and out.corrected == ["C1", "C2"], "导入端处理结果：两条均 已接件→已更正")
    act.check([rec["kind"] for rec in out.records if rec["item_id"] == "C1"]
              == [KIND_ACCEPTED, KIND_CORRECTED], "C1 留有 已接件、已更正 两条记载")
    act.check(w.desk.catalog.is_effective("C1") and w.desk.catalog.is_effective("C2"),
              "看板查询：C1、C2 的馆内更正均已生效")
    kaq = w.desk.catalog.get("bra", "kaq")
    act.check(kaq is not None and kaq["count"] == 2 and kaq["sources"].get(w.jia_mid) == 1
              and kaq["sources"].get(w.yi_mid) == 1, "馆内 bra|kaq 保留双来源计数（各 1）")
    act.check(w.desk.audit.verify_chain(), "审计哈希链完整可核对")
    act.check([q["cataloger_id"] for q in w.desk.who_can_process(DEMO_DAY)] == [CAT_LI, CAT_WANG],
              "当日有权继续处理的编目人：cat-li、cat-wang")
    return act


def act2_source_returned(root: str, key: bytes) -> Act:
    act = Act("act2-source-returned", "第二幕｜挪走来源甲：共享同词 C1 可转，独源 C2 退审（核心）")
    w = World(os.path.join(root, act.slug), key)
    # 签单基线登记在双来源仍在的 V0（_prepare 同时完成 V0 快照导入与首次复勘）。
    c, _snap0, _r0 = _prepare(w, act, at=T_MORNING, commission_id="CMM-ACT2-0002")
    act.say("签单时基线（V0）：" + json.dumps(c.baseline_coverage, ensure_ascii=False, sort_keys=True))
    exit_result = w.device.exit(JIA_TOKEN)
    act.say("来源甲交还词库：device.exit(甲令牌) = %s" % exit_result)
    act.say("退出后引擎计数 counts_for('bra ') = %s" % json.dumps(w.device.counts_for("bra "), sort_keys=True))
    act.check(w.device.counts_for("bra ") == {"ka": 1}, "与独立工作树旧例一致：甲退出后 bra->ka 计数 2→1")
    act.check(w.device.suggest("bra ") == ["ka"], "同词获两人支持时一人退出，ka 仍由乙支持而出现")
    act.check("bra mi" not in json.dumps(w.device.counts_for("bra ")), "甲独有的 bra->mi 随其退出消失")
    act.say("退出后真实覆盖：" + w.coverage_text())

    snap = w.office.snapshot(created_at=T_REVIEW_11)
    w.desk.catalog.import_snapshot(snap, imported_at=T_REVIEW_11)
    r = w.office.rereview(c, reviewed_at=T_REVIEW_11, snapshot=snap)
    act.data["result"] = r.to_dict()
    for ri in r.items:
        act.say("复勘 %s：eligible=%s code=%s" % (ri.item_id, ri.eligible, ri.code))
        act.say("    %s" % ri.reason)
    c1 = r.item("C1")
    c2 = r.item("C2")
    act.check(c1.eligible and c1.code == "in_coverage_partial_source"
              and c1.remaining_sources == [w.yi_mid],
              "C1（两人共教同词）：甲交还后乙仍支持，仍属委托覆盖，判定可受理")
    act.check((not c2.eligible) and c2.code == "usage_absent"
              and c2.covered_sources == [w.jia_mid] and c2.remaining_sources == [],
              "C2（仅甲支持）：甲交还后该用例随精确减扣消失（usage_absent），"
              "基线证据显示唯一覆盖来源已不在，不再属于委托覆盖，判退审")

    out = w.desk.intake(c, r, CAT_LI, T_REVIEW_11, revision_id="REV-20261207-ACT2-02")
    act.data["outcome"] = out.to_dict()
    act.say("资料馆导入（李编目）→ %s：%s" % (out.code, out.message))
    act.check(out.ok and out.corrected == ["C1"] and [x["item_id"] for x in out.returned] == ["C2"],
              "导入端三类变化分流：C1 已接件+已更正；C2 退审（covered_sources_gone）")
    c1_recs = w.desk.audit.query(commission_id=c.commission_id, item_id="C1")
    c2_recs = w.desk.audit.query(commission_id=c.commission_id, item_id="C2")
    act.check([r["kind"] for r in c1_recs] == [KIND_ACCEPTED, KIND_CORRECTED], "C1 记载链：已接件→已更正")
    act.check([r["kind"] for r in c2_recs] == [KIND_RETURNED], "C2 记载链：退审（含原因与证据）")
    act.check(w.desk.catalog.is_effective("C1") and not w.desk.catalog.is_effective("C2"),
              "业务看板：馆内只有 C1 更正生效，C2 未生效")
    kaq = w.desk.catalog.get("bra", "kaq")
    act.check(kaq is not None and kaq["count"] == 1 and kaq["sources"] == {w.yi_mid: 1},
              "生效的 bra|kaq 只保留剩余来源乙的计数 1（更正不改变来源归因）")
    act.check(w.desk.audit.verify_chain(), "审计哈希链完整")
    act.data["answer"] = "能正式转到资料馆并生效的是 C1：bra ka → bra kaq（两人共教、一人退出后仍被乙支持的同词）；C2 因唯一来源交还而退审。"
    act.say("【本问答案】" + act.data["answer"])
    return act


def act3_all_sources_gone(root: str, key: bytes) -> Act:
    act = Act("act3-all-gone", "第三幕｜覆盖来源全部交还、新来源补位：两条均退，不发修订不占槽")
    w = World(os.path.join(root, act.slug), key)
    c, _s, _r = _prepare(w, act, at=T_MORNING, commission_id="CMM-ACT3-0003")
    w.device.exit(JIA_TOKEN)
    w.device.exit(YI_TOKEN)
    # 新来源丙在旧来源都走后教了同一个 bra ka —— 但它不在签单基线里。
    bing_mid = w.device.join(BING_TOKEN)
    w.device.learn(BING_TOKEN, ["bra ka lo"])
    act.say("甲、乙先后交还；新来源丙 %s 后来教了 bra ka lo" % bing_mid)
    act.say("当前覆盖：" + w.coverage_text())

    snap = w.office.snapshot(created_at=T_REVIEW_1130)
    w.desk.catalog.import_snapshot(snap, imported_at=T_REVIEW_1130)
    r = w.office.rereview(c, reviewed_at=T_REVIEW_1130, snapshot=snap)
    for ri in r.items:
        act.say("复勘 %s：eligible=%s code=%s | %s" % (ri.item_id, ri.eligible, ri.code, ri.reason))
    act.check(not r.item("C1").eligible and r.item("C1").code == "covered_sources_gone"
              and r.item("C1").current_support.get(bing_mid) == 1,
              "C1：原覆盖来源甲、乙均已交还；丙虽是新支持却不在委托覆盖内 → covered_sources_gone")
    act.check(not r.item("C2").eligible and r.item("C2").code == "usage_absent",
              "C2：bra mi 用例在当前材料中彻底消失 → usage_absent")

    out = w.desk.intake(c, r, CAT_LI, T_REVIEW_1130)
    act.data["outcome"] = out.to_dict()
    act.check(out.ok and out.corrected == [] and len(out.returned) == 2 and out.revision_id is None,
              "整批无一条可受理：两条退审，本次不发出修订")
    act.check(w.desk.slots.get(c.commission_id, DEMO_DAY) is None, "全部退审时不占用一班一次修订槽")
    act.check(not w.desk.catalog.is_effective("C1") and not w.desk.catalog.is_effective("C2"),
              "馆内无任何更正生效")
    act.check(w.desk.audit.verify_chain(), "审计哈希链完整")
    return act


def act4_cataloger_revoked(root: str, key: bytes) -> Act:
    act = Act("act4-cataloger", "第四幕｜单独撤销李编目当日资格：李被拒，王继续处理并生效")
    w = World(os.path.join(root, act.slug), key)
    c, _s, r = _prepare(w, act, items=[C1], commission_id="CMM-ACT4-0004")
    act.check(w.desk.roster.revoke(CAT_LI, DEMO_DAY) is True, "单独撤销 cat-li 在 %s 的接收资格" % DEMO_DAY)
    act.check(w.desk.roster.revoke("cat-nobody", DEMO_DAY) is False, "撤销不存在的资格返回 False")
    act.check([q["cataloger_id"] for q in w.desk.who_can_process(DEMO_DAY)] == [CAT_WANG],
              "撤销后当日有权处理者只剩 cat-wang")

    blocked = w.desk.intake(c, r, CAT_LI, T_MORNING)
    act.data["blocked"] = blocked.to_dict()
    act.say("李编目尝试收件 → %s：%s" % (blocked.code, blocked.message))
    act.check(blocked.decision == "rejected" and blocked.code == "cataloger_unqualified",
              "李编目资格失效，整单退审并记载")
    act.check(blocked.records[-1]["detail"]["authorized_today"] == [CAT_WANG],
              "退审记载中写明当日仍可处理的编目人")
    act.check(w.desk.slots.get(c.commission_id, DEMO_DAY) is None, "资格失败不占用修订槽")
    act.check(not w.desk.catalog.is_effective("C1"), "被拒后馆内更正尚未生效")

    ok = w.desk.intake(c, r, CAT_WANG, T_MORNING, revision_id="REV-20261207-ACT4-04")
    act.data["accepted_by_wang"] = ok.to_dict()
    act.say("王编目(%s)凭有效资格继续 → %s：%s" % (CAT_WANG, ok.code, ok.message))
    act.check(ok.ok and ok.corrected == ["C1"], "王编目受理成功，C1 已更正生效")
    operators = {rec["operator"] for rec in w.desk.audit.query(commission_id=c.commission_id, kind=KIND_CORRECTED)}
    act.check(operators == {CAT_WANG}, "已更正记载的操作人是王编目（李的被拒尝试只留退审）")
    act.check(w.desk.catalog.is_effective("C1") and w.desk.audit.verify_chain(),
              "看板可见 C1 已生效，审计链完整")
    return act


def act5_one_revision(root: str, key: bytes) -> Act:
    act = Act("act5-one-revision", "第五幕｜交车人联系不上后当班只发一次修订：重复发件一律拒绝")
    w = World(os.path.join(root, act.slug), key)
    c, _s, r = _prepare(w, act, commission_id="CMM-ACT5-0005")
    first = w.desk.intake(c, r, CAT_LI, T_MORNING, revision_id="REV-20261207-ACT5-05")
    act.check(first.ok and len(first.corrected) == 2, "第一次修订正常发出：REV-...ACT5-05")

    second = w.desk.intake(c, r, CAT_LI, "2026-12-07T10:30:00")
    act.data["second"] = second.to_dict()
    act.say("李编目第二次发件 → %s：%s" % (second.code, second.message))
    act.check(second.decision == "rejected" and second.code == "revision_already_used",
              "同一委托本班第二次修订被拒（revision_already_used）")

    third = w.desk.intake(c, r, CAT_WANG, "2026-12-07T10:45:00")
    act.check(third.decision == "rejected" and third.code == "revision_already_used",
              "换王编目再发同样被拒：槽位按委托+班次，不按人")
    act.check(len(w.desk.catalog.corrections()) == 2, "馆内更正史仍只有第一次的 2 条，未重复应用")
    slot = w.desk.slots.get(c.commission_id, DEMO_DAY)
    act.check(slot and slot["revision_id"] == "REV-20261207-ACT5-05" and slot["operator"] == CAT_LI,
              "修订槽记载唯一修订及其操作人")
    act.check(w.desk.audit.verify_chain(), "三次收件（成功+两次拒）全部在哈希链上可查")
    return act


def act6_missed_shift(root: str, key: bytes) -> Act:
    act = Act("act6-missed-shift", "第六幕｜错过本班：截止后被拒留痕，次班凭仍有效委托复勘补救")
    w = World(os.path.join(root, act.slug), key)
    w.desk.roster.grant(CAT_LI, NEXT_DAY, name="李编目")
    w.desk.roster.grant(CAT_WANG, NEXT_DAY, name="王编目")
    c, snap0, r0 = _prepare(
        w, act, at=T_MORNING, items=[C1], commission_id="CMM-ACT6-0006",
        valid_until=VALID_UNTIL_NEXT,
    )
    late = w.desk.intake(c, r0, CAT_LI, T_LATE)
    act.data["late"] = late.to_dict()
    act.say("18:30（截止 18:00）李编目收件 → %s：%s" % (late.code, late.message))
    act.check(late.decision == "rejected" and late.code == "shift_closed",
              "错过本班：截止后收件判 shift_closed 并写退审记载")
    act.check(w.desk.slots.get(c.commission_id, DEMO_DAY) is None, "迟到的尝试不占用修订槽")
    act.check(not w.desk.catalog.is_effective("C1"), "当日馆内更正未生效")

    # 次班：设备材料未变，重新构建同版本快照并复勘（不联系交车人）。
    snap1 = w.office.snapshot(created_at=T_NEXT_MORNING)
    w.desk.catalog.import_snapshot(snap1, imported_at=T_NEXT_MORNING)
    r1 = w.office.rereview(c, reviewed_at=T_NEXT_MORNING, snapshot=snap1)
    act.check(not r1.version_drift and r1.eligible_item_ids == ["C1"],
              "次班复勘：委托仍有效、内容版本一致，C1 仍可受理")
    next_out = w.desk.intake(c, r1, CAT_LI, T_NEXT_MORNING, revision_id="REV-20261208-ACT6-06")
    act.data["next_day"] = next_out.to_dict()
    act.say("次日 09:00 次班收件 → %s：%s" % (next_out.code, next_out.message))
    act.check(next_out.ok and next_out.corrected == ["C1"], "次班凭仍有效的委托+复勘完成更正")
    day2_rec = w.desk.audit.query(commission_id=c.commission_id, kind=KIND_ACCEPTED)[-1]
    act.check(day2_rec["detail"].get("cross_shift") is True, "跨班受理在接件记载中标注 cross_shift")
    act.check(w.desk.catalog.is_effective("C1") and w.desk.audit.verify_chain(),
              "馆内 C1 已生效；两天的拒绝与受理同在一条哈希链上")

    # 对照：若委托只到当日 23:59，次日复勘即使内容没变也过不了有效期。
    w2 = World(os.path.join(root, act.slug + "-expired"), key)
    c2e, _s, r2e = _prepare(
        w2, act, at=T_MORNING, items=[C1], commission_id="CMM-ACT6B-0006B",
        valid_until=VALID_UNTIL_DAY1_END,
    )
    w2.desk.roster.grant(CAT_LI, NEXT_DAY, name="李编目")
    snap_e = w2.office.snapshot(created_at=T_NEXT_MORNING)
    w2.desk.catalog.import_snapshot(snap_e, imported_at=T_NEXT_MORNING)
    r_e = w2.office.rereview(c2e, reviewed_at=T_NEXT_MORNING, snapshot=snap_e)
    expired = w2.desk.intake(c2e, r_e, CAT_LI, T_NEXT_MORNING)
    act.data["expired_next_day"] = expired.to_dict()
    act.say("对照：委托有效期仅到当日末，次日收件 → %s" % expired.code)
    act.check(expired.code == "commission_expired",
              "委托已失效时次班也不能受理（交车人联系不上则只能等重新委托）——取舍的另一面")
    return act


def act7_over_rights(root: str, key: bytes) -> Act:
    act = Act("act7-over-rights", "第七幕｜超出更正权利：夹带条目、伪造/错绑复勘结果全部被拒")
    w = World(os.path.join(root, act.slug), key)
    c, _s, r = _prepare(w, act, items=[C1], commission_id="CMM-ACT7-0007")

    smuggled = CorrectionItem("C9", "bra", "zu", "zuq", note="当班试图夹带的委托外更正")
    extra = w.desk.intake(c, r, CAT_LI, T_MORNING, extra_items=[smuggled])
    act.data["extra"] = extra.to_dict()
    act.say("夹带委托外条目 C9 → %s：%s" % (extra.code, extra.message))
    act.check(extra.code == "outside_commission", "夹带超出更正权利的条目被整单退审")
    act.check(w.desk.slots.get(c.commission_id, DEMO_DAY) is None and not w.desk.catalog.is_effective("C1"),
              "夹带被拒不占槽、不改动馆内目录")

    forged_sig = dataclasses.replace(r, signature="0" * 64)
    bad_sig = w.desk.intake(c, forged_sig, CAT_LI, T_MORNING)
    act.check(bad_sig.code == "result_invalid", "签名被改的复勘结果核验失败")

    wrong_link = dataclasses.replace(r, commission_hash="0" * 64)
    wrong_link.sign(w.key)  # 用公章密钥重新签名，但绑定的是别的委托哈希
    bad_link = w.desk.intake(c, wrong_link, CAT_LI, T_MORNING)
    act.data["hash_link"] = bad_link.to_dict()
    act.check(bad_link.code == "hash_link_mismatch", "结果与委托哈希绑定不一致时拒绝导入")
    act.check(w.desk.audit.verify_chain(), "所有拒绝尝试均入哈希链记载")
    return act


def act8_locked_alternative(root: str, key: bytes) -> Act:
    act = Act("act8-locked-alt", "第八幕｜对照方案甲：委托方提前锁定可改范围（锁定快照 + 锁定策略）")
    w = World(os.path.join(root, act.slug), key)
    # 先对签单时的 V0 材料做锁定快照：可改范围与内容版本在签单时一并锁死。
    locked_snap = w.office.snapshot(created_at=T_MORNING)
    c = w.office.sign_commission(
        client="交车人·周师傅", client_token=CLIENT_TOKEN, receipt_id="QS-20261207-LOCK",
        items=[C1, C2], shift_day=DEMO_DAY,
        valid_from="2026-12-07T08:00:00", valid_until=VALID_UNTIL_NEXT,
        signed_at=T_MORNING, policy=POLICY_LOCKED, commission_id="CMM-ACT8-0008",
    )
    w.desk.catalog.import_snapshot(locked_snap, imported_at=T_MORNING)
    # 之后甲的来源交还：实时材料已变，但锁定范围与锁定快照不受影响。
    w.device.exit(JIA_TOKEN)
    live_fp, _epochs = device_fingerprint(w.device)
    act.say("锁定后甲交还来源；实时材料指纹变为 %s…（锁定快照指纹仍为 %s…）"
            % (live_fp[:12], locked_snap.version.fingerprint[:12]))
    r = w.office.rereview(c, reviewed_at=T_REVIEW_11, snapshot=locked_snap)
    for ri in r.items:
        act.say("锁定复勘 %s：eligible=%s code=%s" % (ri.item_id, ri.eligible, ri.code))
    act.check(all(i.eligible for i in r.items), "锁定策略下两条都在签单锁定清单内，复勘均受理")
    out = w.desk.intake(c, r, CAT_WANG, T_REVIEW_11, revision_id="REV-20261207-ACT8-08")
    act.data["outcome"] = out.to_dict()
    act.check(out.ok and out.corrected == ["C1", "C2"], "按锁定快照完成两条更正（不被后续来源交还缩减）")
    act.check(w.desk.catalog.is_effective("C1") and w.desk.catalog.is_effective("C2"),
              "馆内两条锁定更正均生效（应用的是签单锁定的 V0 手稿）")
    act.check(w.desk.audit.verify_chain(), "审计哈希链完整")
    act.say("取舍对照：锁定方案免去复勘时的来源不确定性、不会因来源交还而漏改；")
    act.say("代价是锁定后材料已随来源交还变化时，更正仍落在冻结手稿上——本任务选定 live-rereview。")
    return act


ACTS: List[Callable[[str, bytes], Act]] = [
    act1_baseline,
    act2_source_returned,
    act3_all_sources_gone,
    act4_cataloger_revoked,
    act5_one_revision,
    act6_missed_shift,
    act7_over_rights,
    act8_locked_alternative,
]


def render_report(report: dict) -> str:
    lines: List[str] = []
    lines.append("图书车修词委托 · 端到端业务演练报告")
    lines.append("=" * 72)
    lines.append("演练日（剧本固定）：%s；资料馆收件截止：18:00" % DEMO_DAY)
    lines.append("选定运行策略：live-rereview（复勘时凭仍有效委托+真实内容定受理部分）")
    lines.append("")
    for act in report["acts"]:
        lines.append("-" * 72)
        lines.append(act["title"])
        lines.append("-" * 72)
        lines.extend(act["lines"])
        lines.append("结果：%s" % ("通过" if act["ok"] else "存在失败断言"))
        lines.append("")
    lines.append("=" * 72)
    lines.append("总结果：%s（%d/%d 幕通过）" % (
        "全部通过" if report["ok"] else "有失败",
        sum(1 for a in report["acts"] if a["ok"]), len(report["acts"])))
    return "\n".join(lines)


def run_all(root: Optional[str] = None, *, echo: bool = True) -> dict:
    """运行全部幕；``root`` 为证据目录（每幕一个子目录 + report.*）。"""
    if root is None:
        root = tempfile.mkdtemp(prefix="bookcart-scenario-")
    os.makedirs(root, exist_ok=True)
    key = seal.new_key()
    with open(os.path.join(root, "office.key"), "wb") as fh:
        fh.write(key)

    act_reports = []
    for fn in ACTS:
        act = fn(root, key)
        act_reports.append({
            "slug": act.slug,
            "title": act.title,
            "ok": act.ok,
            "lines": act.lines,
            "failures": act.failures,
            "data": act.data,
        })

    report = {
        "ok": all(a["ok"] for a in act_reports),
        "root": os.path.abspath(root),
        "day": DEMO_DAY,
        "chosen_policy": POLICY_LIVE,
        "acts": act_reports,
    }
    text = render_report(report)
    with open(os.path.join(root, "report.txt"), "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    with open(os.path.join(root, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
    with open(os.path.join(root, "report.md"), "w", encoding="utf-8") as fh:
        fh.write("# 图书车修词委托 · 端到端演练报告\n\n```\n" + text + "\n```\n")
    if echo:
        print(text)
        print("\n证据目录：%s" % report["root"])
    return report


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="synth_ime.scenario", description=__doc__)
    p.add_argument("root", nargs="?", default="/workspace/cart-work",
                   help="证据/工作目录（默认 /workspace/cart-work）")
    args = p.parse_args(argv)
    report = run_all(args.root, echo=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
