"""Tests for the cart correction-commission / version-rereview / archive intake
layer (任务 2360 的业务增量).

Every scenario from the brief is encoded here with deterministic synthetic words:

* the old shared-word example (two sources support ``bra -> ka``; one exits and
  the usage survives with count reduced exactly by one);
* verifiable correction commissions (client sign-off + office HMAC seal);
* version re-review adjudicating whether a pending word still belongs to the
  commission-covered usage portion after a source is returned;
* the archive import endpoint consuming a *real* signed rereview result and the
  day's intake permissions, recording accepted / returned / corrected changes in
  a hash-chained ledger;
* individually revoking a cataloger's qualification;
* one revision per commission per shift; missed shift vs. over-rights gates;
* the locked-scope alternative policy; end-to-end scenario and CLI entry.
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from synth_ime import cart, scenario
from synth_ime.archive import (
    ArchiveDesk,
    JsonDoc,
    KIND_ACCEPTED,
    KIND_CORRECTED,
    KIND_RETURNED,
)
from synth_ime.engine import Device, MemoryStore
from synth_ime.organize import (
    CommissionBook,
    CorrectionCommission,
    CorrectionItem,
    OrganizerOffice,
    POLICY_LIVE,
    POLICY_LOCKED,
    RereviewResult,
    build_coverage,
    verify_client_signoff,
    verify_office_seal,
)

KEY = b"cart-bureau-test-key-32bytes!!"  # 32 bytes
JIA = "j" * 64
YI = "y" * 64
BING = "c" * 64
CLIENT = "z" * 64
LI = "cat-li"
WANG = "cat-wang"
DAY = "2026-12-07"
T = "2026-12-07T10:00:00"
T11 = "2026-12-07T11:00:00"
LATE = "2026-12-07T18:30:00"
NEXT = "2026-12-08T09:00:00"
VU_NEXT = "2026-12-08T18:00:00"
VU_DAY_END = "2026-12-07T23:59:59"

C1 = CorrectionItem("C1", "bra", "ka", "kaq", note="两人共教的同词")
C2 = CorrectionItem("C2", "bra", "mi", "miq", note="仅甲贡献")


def make_world(*, roster_days=(DAY,)):
    dev = Device(MemoryStore())
    book = CommissionBook(MemoryStore())
    office = OrganizerOffice(dev, book, KEY)
    doc = JsonDoc(MemoryStore())
    desk = ArchiveDesk(doc, KEY)
    jia_mid = dev.join(JIA)
    yi_mid = dev.join(YI)
    dev.learn(JIA, ["bra ka lo", "bra mi po"])
    dev.learn(YI, ["bra ka zu"])
    for day in roster_days:
        desk.roster.grant(LI, day, name="李编目")
        desk.roster.grant(WANG, day, name="王编目")
    return SimpleNamespace(dev=dev, book=book, office=office, doc=doc, desk=desk,
                           jia_mid=jia_mid, yi_mid=yi_mid)


def sign_review(w, items=(C1, C2), *, at=T, policy=POLICY_LIVE, cid="CMM-TEST-0001",
                valid_until=VU_NEXT, review_at=None, snapshot=None, import_snapshot=True):
    c = w.office.sign_commission(
        client="交车人·周师傅", client_token=CLIENT, receipt_id="QS-TEST-001",
        items=list(items), shift_day=DAY, valid_from=DAY + "T08:00:00",
        valid_until=valid_until, signed_at=at, policy=policy, commission_id=cid,
    )
    if snapshot is None:
        snapshot = w.office.snapshot(created_at=at)
    if import_snapshot:
        w.desk.catalog.import_snapshot(snapshot, imported_at=at)
    r = w.office.rereview(c, reviewed_at=review_at or at, snapshot=snapshot)
    return c, snapshot, r


class CoverageAndOldExample(unittest.TestCase):
    def test_shared_word_two_sources_then_one_exit_matches_old_example(self):
        w = make_world()
        cov = build_coverage(w.dev)
        self.assertEqual(cov[("bra", "ka")], {w.jia_mid: 1, w.yi_mid: 1})
        self.assertEqual(w.dev.counts_for("bra ")["ka"], 2)
        # Before any exit: ka count 2 (two sources) ranks above jia-only mi count 1.
        self.assertEqual(w.dev.suggest("bra "), ["ka", "mi"])

        self.assertEqual(w.dev.exit(JIA), "revoked")
        # Exactly the worktree-confirmed behaviour: count 2 -> 1, word survives.
        self.assertEqual(w.dev.counts_for("bra "), {"ka": 1})
        self.assertEqual(w.dev.suggest("bra "), ["ka"])
        cov2 = build_coverage(w.dev)
        self.assertEqual(cov2[("bra", "ka")], {w.yi_mid: 1})
        self.assertNotIn(("bra", "mi"), cov2)  # jia-only usage gone

        w.dev.exit(YI)
        self.assertEqual(w.dev.counts_for("bra "), {})
        self.assertEqual(w.dev.suggest("bra "), [])

    def test_base_source_attribution_is_separate_and_stable(self):
        d = Device(MemoryStore())
        d.set_base(["bra ka lo"])
        d.learn(JIA, ["bra ka zu"])
        cov = build_coverage(d)
        self.assertEqual(cov[("bra", "ka")], {"base": 1, d.member_id(JIA): 1})
        d.exit(JIA)
        cov2 = build_coverage(d)
        self.assertEqual(cov2[("bra", "ka")], {"base": 1})


class CommissionSigning(unittest.TestCase):
    def test_double_signature_verifies_and_round_trips(self):
        w = make_world()
        c, _s, _r = sign_review(w, items=[C1], cid="CMM-SIGN-1")
        self.assertTrue(verify_office_seal(c, KEY))
        self.assertTrue(verify_client_signoff(c, CLIENT))
        self.assertFalse(verify_client_signoff(c, "wrong-token" + "0" * 56))
        # Serialization round trip preserves signatures and hashes.
        c2 = CorrectionCommission.from_dict(json.loads(json.dumps(c.to_dict())))
        self.assertEqual(c2.commission_hash(), c.commission_hash())
        self.assertTrue(verify_office_seal(c2, KEY))
        # Wrong bureau key fails.
        self.assertFalse(verify_office_seal(c, b"other-key" + b"x" * 24))

    def test_tampered_item_breaks_office_seal(self):
        w = make_world()
        c, _s, _r = sign_review(w, items=[C1], cid="CMM-TAMPER-1")
        c.items[0] = dataclasses.replace(C1, corrected="ZZZ")
        self.assertFalse(verify_office_seal(c, KEY))
        with self.assertRaises(Exception):
            w.office.rereview(c)  # rereview refuses an unsealed commission

    def test_empty_or_identical_correction_rejected(self):
        w = make_world()
        with self.assertRaises(Exception):
            w.office.sign_commission(
                client="x", client_token=CLIENT, receipt_id="r", items=[],
                shift_day=DAY, valid_from=DAY + "T08:00:00", valid_until=VU_NEXT,
            )
        with self.assertRaises(Exception):
            CorrectionItem("X", "bra", "ka", "ka")


class RereviewAdjudication(unittest.TestCase):
    def test_both_sources_live_all_eligible(self):
        w = make_world()
        c, _s, r = sign_review(w)
        self.assertEqual(r.eligible_item_ids, ["C1", "C2"])
        self.assertTrue(all(i.eligible for i in r.items))
        self.assertEqual(r.item("C1").code, "in_coverage")
        self.assertFalse(r.version_drift)
        self.assertTrue(r.verify(KEY))

    def test_one_covered_source_returned_splits_verdicts(self):
        w = make_world()
        c, _s0, _r0 = sign_review(w, at=T, cid="CMM-SPLIT-1")
        w.dev.exit(JIA)  # move away one of the two contributors (and C2's only source)
        snap = w.office.snapshot(created_at=T11)
        r = w.office.rereview(c, reviewed_at=T11, snapshot=snap)
        c1, c2 = r.item("C1"), r.item("C2")
        self.assertTrue(c1.eligible)
        self.assertEqual(c1.code, "in_coverage_partial_source")
        self.assertEqual(c1.covered_sources, sorted([w.jia_mid, w.yi_mid]))
        self.assertEqual(c1.remaining_sources, [w.yi_mid])
        self.assertEqual(c1.current_support, {w.yi_mid: 1})
        self.assertFalse(c2.eligible)
        self.assertEqual(c2.code, "usage_absent")
        self.assertEqual(c2.covered_sources, [w.jia_mid])
        self.assertEqual(c2.remaining_sources, [])
        self.assertTrue(r.version_drift)  # V0 signing version != post-exit version

    def test_all_covered_sources_gone_new_source_does_not_inherit_right(self):
        w = make_world()
        c, _s, _r = sign_review(w, items=[C1], cid="CMM-NEWSRC-1")
        w.dev.exit(JIA)
        w.dev.exit(YI)
        bing_mid = w.dev.join(BING)
        w.dev.learn(BING, ["bra ka lo"])  # a brand-new source now supports bra->ka
        snap = w.office.snapshot(created_at=T11)
        r = w.office.rereview(c, reviewed_at=T11, snapshot=snap)
        c1 = r.item("C1")
        self.assertFalse(c1.eligible)
        self.assertEqual(c1.code, "covered_sources_gone")
        self.assertEqual(c1.remaining_sources, [])
        self.assertEqual(c1.current_support, {bing_mid: 1})
        self.assertIn(bing_mid, c1.reason)  # reason names the out-of-scope new source

    def test_expired_commission_items_returned(self):
        w = make_world()
        c, _s, r = sign_review(w, items=[C1], cid="CMM-EXP-1", valid_until=VU_DAY_END,
                                at=NEXT, review_at=NEXT)
        self.assertFalse(r.within_validity)
        self.assertFalse(r.item("C1").eligible)
        self.assertEqual(r.item("C1").code, "commission_expired")

    def test_locked_policy_keeps_scope_after_source_exit(self):
        w = make_world()
        locked_snap = w.office.snapshot(created_at=T)
        c = w.office.sign_commission(
            client="周", client_token=CLIENT, receipt_id="QS-LOCK", items=[C1, C2],
            shift_day=DAY, valid_from=DAY + "T08:00:00", valid_until=VU_NEXT,
            signed_at=T, policy=POLICY_LOCKED, commission_id="CMM-LOCK-1",
        )
        w.desk.catalog.import_snapshot(locked_snap, imported_at=T)
        w.dev.exit(JIA)  # live material drifts, but the locked scope is frozen
        r = w.office.rereview(c, reviewed_at=T11, snapshot=locked_snap)
        self.assertEqual(r.policy, POLICY_LOCKED)
        self.assertEqual(r.eligible_item_ids, ["C1", "C2"])
        self.assertTrue(all(i.code == "in_coverage_locked" for i in r.items))


class RosterAndCatalog(unittest.TestCase):
    def test_roster_individual_revocation(self):
        w = make_world()
        self.assertTrue(w.desk.roster.is_authorized(LI, DAY))
        self.assertTrue(w.desk.roster.revoke(LI, DAY))
        self.assertFalse(w.desk.roster.is_authorized(LI, DAY))
        self.assertEqual([q["cataloger_id"] for q in w.desk.roster.authorized(DAY)], [WANG])
        self.assertFalse(w.desk.roster.revoke("ghost", DAY))
        # Other days are independent permissions.
        self.assertFalse(w.desk.roster.is_authorized(LI, "2026-12-08"))

    def test_catalog_apply_and_effective_and_merge(self):
        w = make_world()
        _c, snap, _r = sign_review(w, items=[C1], cid="CMM-CAT-1")
        rec = w.desk.catalog.apply_correction(C1, revision_id="REV-X", operator=LI, at=T)
        self.assertEqual((rec["before"], rec["after"]), ("ka", "kaq"))
        self.assertTrue(w.desk.catalog.is_effective("C1"))
        self.assertEqual(w.desk.catalog.get("bra", "ka")["status"], "corrected")
        self.assertEqual(w.desk.catalog.get("bra", "kaq")["count"], 2)
        # Applying twice to the same old form is refused.
        with self.assertRaises(Exception):
            w.desk.catalog.apply_correction(C1, revision_id="REV-Y", operator=LI, at=T)

    def test_audit_chain_detects_tampering(self):
        w = make_world()
        w.desk.audit.append(KIND_RETURNED, "x", day=DAY, operator=LI, ts=T)
        w.desk.audit.append(KIND_ACCEPTED, "y", day=DAY, operator=LI, ts=T)
        self.assertTrue(w.desk.audit.verify_chain())
        w.desk.audit.data["records"][0]["detail"] = {"tampered": True}
        self.assertFalse(w.desk.audit.verify_chain())


class DeskIntakeFlow(unittest.TestCase):
    def test_happy_path_records_three_change_kinds_and_effective(self):
        w = make_world()
        c, _s, r = sign_review(w, cid="CMM-DESK-1")
        out = w.desk.intake(c, r, LI, T, revision_id="REV-1")
        self.assertTrue(out.ok, out.message)
        self.assertEqual(out.code, "ok")
        self.assertEqual(out.accepted, ["C1", "C2"])
        self.assertEqual(out.corrected, ["C1", "C2"])
        self.assertEqual(out.returned, [])
        kinds = [(rec["item_id"], rec["kind"]) for rec in out.records]
        self.assertIn(("C1", KIND_ACCEPTED), kinds)
        self.assertIn(("C1", KIND_CORRECTED), kinds)
        self.assertIn(("C2", KIND_ACCEPTED), kinds)
        self.assertIn(("C2", KIND_CORRECTED), kinds)
        self.assertTrue(w.desk.catalog.is_effective("C1"))
        self.assertTrue(w.desk.catalog.is_effective("C2"))
        self.assertTrue(w.desk.audit.verify_chain())
        self.assertEqual(w.desk.slots.get(c.commission_id, DAY)["revision_id"], "REV-1")
        # The archive never stores plaintext sentences, only aggregate usage.
        archive_blob = json.dumps(w.doc.data, ensure_ascii=False)
        self.assertNotIn("bra ka lo", archive_blob)
        self.assertNotIn("bra mi po", archive_blob)

    def test_selective_intake_after_source_return(self):
        w = make_world()
        c, _s0, _r0 = sign_review(w, at=T, cid="CMM-DESK-SPLIT")
        w.dev.exit(JIA)
        snap = w.office.snapshot(created_at=T11)
        w.desk.catalog.import_snapshot(snap, imported_at=T11)
        r = w.office.rereview(c, reviewed_at=T11, snapshot=snap)
        out = w.desk.intake(c, r, LI, T11, revision_id="REV-SPLIT")
        self.assertTrue(out.ok)
        self.assertEqual(out.corrected, ["C1"])
        self.assertEqual([x["item_id"] for x in out.returned], ["C2"])
        self.assertEqual(out.returned[0]["code"], "usage_absent")
        self.assertTrue(w.desk.catalog.is_effective("C1"))
        self.assertFalse(w.desk.catalog.is_effective("C2"))
        kaq = w.desk.catalog.get("bra", "kaq")
        self.assertEqual(kaq["sources"], {w.yi_mid: 1})

    def test_revoked_cataloger_blocked_then_other_cataloger_continues(self):
        w = make_world()
        c, _s, r = sign_review(w, items=[C1], cid="CMM-AUTH-1")
        w.desk.roster.revoke(LI, DAY)
        blocked = w.desk.intake(c, r, LI, T)
        self.assertEqual(blocked.decision, "rejected")
        self.assertEqual(blocked.code, "cataloger_unqualified")
        self.assertEqual(blocked.records[-1]["detail"]["authorized_today"], [WANG])
        self.assertIsNone(w.desk.slots.get(c.commission_id, DAY))
        self.assertFalse(w.desk.catalog.is_effective("C1"))
        # The qualified colleague can continue with the same real result.
        ok = w.desk.intake(c, r, WANG, T, revision_id="REV-WANG")
        self.assertTrue(ok.ok, ok.message)
        self.assertEqual(ok.corrected, ["C1"])
        self.assertTrue(w.desk.catalog.is_effective("C1"))
        corrected_ops = {rec["operator"] for rec in
                         w.desk.audit.query(commission_id=c.commission_id, kind=KIND_CORRECTED)}
        self.assertEqual(corrected_ops, {WANG})

    def test_one_revision_per_commission_per_shift(self):
        w = make_world()
        c, _s, r = sign_review(w, cid="CMM-ONCE-1")
        first = w.desk.intake(c, r, LI, T, revision_id="REV-FIRST")
        self.assertTrue(first.ok)
        second = w.desk.intake(c, r, LI, "2026-12-07T10:30:00")
        self.assertEqual(second.code, "revision_already_used")
        third = w.desk.intake(c, r, WANG, "2026-12-07T10:45:00")
        self.assertEqual(third.code, "revision_already_used")
        self.assertEqual(len(w.desk.catalog.corrections()), 2)  # C1 + C2 only

    def test_shift_cutoff_blocks_late_intake_and_next_shift_recovers(self):
        w = make_world(roster_days=(DAY, "2026-12-08"))
        c, _s0, r0 = sign_review(w, items=[C1], cid="CMM-SHIFT-1", valid_until=VU_NEXT)
        late = w.desk.intake(c, r0, LI, LATE)
        self.assertEqual(late.code, "shift_closed")
        self.assertIsNone(w.desk.slots.get(c.commission_id, DAY))
        self.assertFalse(w.desk.catalog.is_effective("C1"))
        # Next shift: fresh same-version snapshot + rereview, cross-shift allowed.
        snap1 = w.office.snapshot(created_at=NEXT)
        w.desk.catalog.import_snapshot(snap1, imported_at=NEXT)
        r1 = w.office.rereview(c, reviewed_at=NEXT, snapshot=snap1)
        out = w.desk.intake(c, r1, LI, NEXT, revision_id="REV-NEXT")
        self.assertTrue(out.ok, out.message)
        self.assertEqual(out.corrected, ["C1"])
        accepted = w.desk.audit.query(commission_id=c.commission_id, kind=KIND_ACCEPTED)[-1]
        self.assertTrue(accepted["detail"]["cross_shift"])
        # The late rejection and the next-day acceptance are both on the chain.
        self.assertTrue(w.desk.audit.verify_chain())

    def test_expired_commission_cannot_be_accepted_next_day(self):
        w = make_world(roster_days=(DAY, "2026-12-08"))
        c, _s, r = sign_review(w, items=[C1], cid="CMM-EXPD-1",
                               valid_until=VU_DAY_END, at=T)
        snap = w.office.snapshot(created_at=NEXT)
        w.desk.catalog.import_snapshot(snap, imported_at=NEXT)
        r2 = w.office.rereview(c, reviewed_at=NEXT, snapshot=snap)
        out = w.desk.intake(c, r2, LI, NEXT)
        self.assertEqual(out.code, "commission_expired")

    def test_over_rights_extra_item_and_forged_result_rejected(self):
        w = make_world()
        c, _s, r = sign_review(w, items=[C1], cid="CMM-RIGHTS-1")
        smuggled = CorrectionItem("C9", "bra", "zu", "zuq")
        extra = w.desk.intake(c, r, LI, T, extra_items=[smuggled])
        self.assertEqual(extra.code, "outside_commission")
        self.assertIsNone(w.desk.slots.get(c.commission_id, DAY))
        self.assertFalse(w.desk.catalog.is_effective("C1"))

        forged = dataclasses.replace(r, signature="0" * 64)
        self.assertEqual(w.desk.intake(c, forged, LI, T).code, "result_invalid")

        wrong_link = dataclasses.replace(r, commission_hash="0" * 64)
        wrong_link.sign(KEY)  # valid signature, but bound to a foreign commission hash
        self.assertEqual(w.desk.intake(c, wrong_link, LI, T).code, "hash_link_mismatch")

        # Item-set mismatch between result and commission is refused too.
        other = RereviewResult.from_dict(r.to_dict())
        other.items = other.items[:0]
        other.eligible_item_ids = []
        other.sign(KEY)
        self.assertEqual(w.desk.intake(c, other, LI, T).code, "result_scope_mismatch")
        self.assertTrue(w.desk.audit.verify_chain())


class PersistenceAndEntryPoints(unittest.TestCase):
    def test_state_survives_reopen_and_chain_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = KEY
            off = OrganizerOffice.open(tmp, bureau_key=key)
            dk = ArchiveDesk.open(tmp, bureau_key=key)
            off.device.learn(JIA, ["bra ka lo", "bra mi po"])
            off.device.learn(YI, ["bra ka zu"])
            dk.roster.grant(LI, DAY)
            c = off.sign_commission(
                client="周", client_token=CLIENT, receipt_id="QS-P", items=[C1],
                shift_day=DAY, valid_from=DAY + "T08:00:00", valid_until=VU_NEXT,
                signed_at=T, commission_id="CMM-PERSIST-1",
            )
            snap = off.snapshot(created_at=T)
            dk.catalog.import_snapshot(snap, imported_at=T)
            r = off.rereview(c, reviewed_at=T, snapshot=snap)
            out = dk.intake(c, r, LI, T, revision_id="REV-P")
            self.assertTrue(out.ok)

            # Reopen from disk like a restarted duty station.
            off2 = OrganizerOffice.open(tmp, bureau_key=key)
            dk2 = ArchiveDesk.open(tmp, bureau_key=key)
            self.assertEqual(off2.book.list_commissions(), ["CMM-PERSIST-1"])
            self.assertEqual(off2.device.counts_for("bra ")["ka"], 2)
            self.assertTrue(dk2.audit.verify_chain())
            self.assertTrue(dk2.catalog.is_effective("C1"))
            self.assertEqual(dk2.slots.get("CMM-PERSIST-1", DAY)["revision_id"], "REV-P")
            view = dk2.commission_view(off2.book.commission("CMM-PERSIST-1"),
                                       off2.book.latest_result_for("CMM-PERSIST-1"))
            self.assertTrue(all(it["archive"]["effective"] for it in view["items"]))

    def test_scenario_run_all_passes_in_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = scenario.run_all(tmp, echo=False)
            self.assertTrue(report["ok"], [a["failures"] for a in report["acts"] if a["failures"]])
            self.assertEqual(len(report["acts"]), 8)
            self.assertTrue(os.path.exists(os.path.join(tmp, "report.md")))
            self.assertTrue(os.path.exists(os.path.join(tmp, "report.json")))
            # The headline act must report the shared word as the transferable one.
            act2 = next(a for a in report["acts"] if a["slug"] == "act2-source-returned")
            self.assertTrue(act2["ok"])
            self.assertIn("C1", act2["data"]["answer"])

    def test_cart_cli_demo_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc = cart.main(["--workdir", tmp, "demo", "--quiet"])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(os.path.join(tmp, "report.txt")))


if __name__ == "__main__":
    unittest.main()
