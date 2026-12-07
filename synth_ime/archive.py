"""资料馆导入端：消费真实复勘结果与当日收件权限。

导入端是更正正式进入资料馆的唯一业务入口。一次收件 :meth:`ArchiveDesk.intake`
依次过闸：

1. **单据核验**：委托与复勘结果的公章 HMAC、结果与委托的哈希绑定、条目集合一致；
2. **班次期限**：在委托有效期内、且处理时刻落在委托班次日的收件截止前
   （"错过本班"被显式判为 ``shift_closed`` 并留痕，而不是静默受理）；
3. **当日收件权限**：编目人在该日的收件资格必须有效；资格可被单独撤销
   （"单独让编目人的接收资格失效"），被拒尝试也写记载且**不占用**本班一次修订；
4. **一班一次修订**：同一委托同一班次日只允许发出一次修订（revision slot），
   重复发件判 ``revision_already_used`` 并留痕；
5. **版本围栏**：导入目录的材料指纹必须与复勘结果的"当前版本"一致，防止复勘后、
   应用前材料又变动（TOCTOU）；
6. **逐条处理三类变化**：
   * 复勘 ``eligible`` 的条目 → 先记 **已接件 accepted**，再把更正应用到馆内
     目录并记 **已更正 corrected**（可查"馆内更正是否已生效"）；
   * 复勘 ``return`` 或过闸失败的条目/整单 → 记 **退审 returned**，带原因码与
     证据（当前支持计数、剩余来源、当日有权编目人等）。

所有记载进同一条**哈希链审计账**（每条含 ``prev_hash`` 与自身哈希），
:meth:`AuditLog.verify_chain` 可核对链是否被改动；状态全部 JSON 原子落盘，
可通过 CLI/API 按委托、条目、类别查询。
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .engine import JsonStore, MemoryStore, Store
from .organize import (
    CorrectionCommission,
    CorrectionItem,
    RereviewResult,
    canon,
    content_hash,
    now_iso,
    parse_dt,
    verify_office_seal,
)

# ---------------------------------------------------------------------------
# 记载类别（任务要求的三类变化）
# ---------------------------------------------------------------------------

KIND_ACCEPTED = "accepted"    # 已接件
KIND_RETURNED = "returned"    # 退审
KIND_CORRECTED = "corrected"  # 已更正

SHIFT_CUTOFF = "18:00"  # 资料馆当班当日收件截止时间（演示/部署可配）


class ArchiveError(Exception):
    """资料馆导入端错误。"""


class RevisionLimit(ArchiveError):
    """该委托本班已经发出过一次修订。"""


# ---------------------------------------------------------------------------
# 单一 JSON 文档（目录 / 权限 / 审计链 / 修订槽共用一个落盘文档）
# ---------------------------------------------------------------------------


class JsonDoc:
    """对一个 :class:`Store` 的薄封装：持有可变 dict，组件各自改分区后统一保存。"""

    def __init__(self, store: Store):
        self.store = store
        raw = store.load()
        self.data: dict = raw if isinstance(raw, dict) else {}

    def save(self) -> None:
        self.store.save(self.data)


# ---------------------------------------------------------------------------
# 馆内材料目录（更正生效的落点）
# ---------------------------------------------------------------------------


class ArchiveCatalog:
    """资料馆收藏的合成词用例目录；更正以"词用例改形"落到这里并留版本史。"""

    def __init__(self, doc: JsonDoc):
        self.doc = doc
        self.data = doc.data.setdefault("catalog", {
            "kind": "archive-catalog-v1",
            "fingerprint": None,
            "imported_at": None,
            "entries": {},
            "corrections": [],
        })

    def import_snapshot(self, snapshot, *, imported_at: Optional[str] = None) -> int:
        """导入整理处复勘同批的真实材料快照（替换当前目录内容，保留更正史）。"""
        entries = {}
        for ent in snapshot.entries:
            key = "%s|%s" % (ent["context"], ent["target"])
            entries[key] = {
                "context": ent["context"],
                "target": ent["target"],
                "count": int(ent["count"]),
                "sources": dict(ent["sources"]),
                "status": "live",           # live | corrected（旧形墓碑）
                "corrected_to": None,
                "revision_id": None,
                "item_id": None,
            }
        self.data["entries"] = entries
        self.data["fingerprint"] = snapshot.version.fingerprint
        self.data["imported_at"] = imported_at or now_iso()
        self.doc.save()
        return len(entries)

    @property
    def fingerprint(self) -> Optional[str]:
        return self.data.get("fingerprint")

    def get(self, context: str, target: str) -> Optional[dict]:
        return self.data["entries"].get("%s|%s" % (context, target))

    def apply_correction(self, item: CorrectionItem, *, revision_id: str,
                         operator: str, at: str) -> dict:
        """把一条已接件更正应用到馆内目录，返回更正记载。"""
        old = self.get(item.context, item.target)
        if old is None:
            raise ArchiveError("馆内目录缺少待更正词用例：%s" % item.key_string)
        if old.get("status") == "corrected":
            raise ArchiveError("词用例 %s 已经更正过" % item.key_string)

        new_key = "%s|%s" % (item.context, item.corrected)
        existing = self.data["entries"].get(new_key)
        if existing is not None:
            # 更正后的词形若已在目录中（例如另一来源/旧料），按计数与来源合并，
            # 与设备合并计数语义保持一致。
            existing["count"] = int(existing.get("count", 0)) + int(old["count"])
            for src, cnt in old.get("sources", {}).items():
                existing.setdefault("sources", {})[src] = existing["sources"].get(src, 0) + int(cnt)
            existing["status"] = "live"
        else:
            self.data["entries"][new_key] = {
                "context": item.context,
                "target": item.corrected,
                "count": int(old["count"]),
                "sources": dict(old.get("sources", {})),
                "status": "live",
                "corrected_to": None,
                "revision_id": revision_id,
                "item_id": item.item_id,
            }

        old["status"] = "corrected"
        old["corrected_to"] = item.corrected
        old["revision_id"] = revision_id
        old["item_id"] = item.item_id

        record = {
            "revision_id": revision_id,
            "item_id": item.item_id,
            "context": item.context,
            "before": item.target,
            "after": item.corrected,
            "operator": operator,
            "at": at,
            "count": int(old["count"]),
            "sources": dict(old.get("sources", {})),
        }
        self.data["corrections"].append(record)
        self.doc.save()
        return record

    def correction_record(self, item_id: str) -> Optional[dict]:
        return next((r for r in self.data["corrections"] if r["item_id"] == item_id), None)

    def is_effective(self, item_id: str) -> bool:
        """馆内更正是否已生效：有更正史，且更正后词形条目存活并绑定同一修订。"""
        rec = self.correction_record(item_id)
        if rec is None:
            return False
        entry = self.get(rec["context"], rec["after"])
        return bool(
            entry is not None
            and entry.get("status") == "live"
            and entry.get("revision_id") == rec["revision_id"]
        )

    def corrections(self) -> List[dict]:
        return list(self.data.get("corrections", []))


# ---------------------------------------------------------------------------
# 当日收件权限（编目人资格）
# ---------------------------------------------------------------------------


class IntakeRoster:
    """按日登记编目人的收件资格；可对单人单独撤销。"""

    def __init__(self, doc: JsonDoc):
        self.doc = doc
        self.data = doc.data.setdefault("roster", {"days": {}})

    def grant(self, cataloger_id: str, day: str, name: Optional[str] = None,
              roles: Optional[List[str]] = None) -> dict:
        day_doc = self.data["days"].setdefault(day, {})
        qualification = day_doc.get(cataloger_id, {"cataloger_id": cataloger_id})
        qualification.update({
            "cataloger_id": cataloger_id,
            "name": name or cataloger_id,
            "active": True,
            "roles": roles or ["cataloger"],
            "granted_at": now_iso(),
        })
        qualification.pop("revoked_at", None)
        day_doc[cataloger_id] = qualification
        self.doc.save()
        return dict(qualification)

    def revoke(self, cataloger_id: str, day: str) -> bool:
        """单独让某编目人当日接收资格失效；返回该资格是否存在。"""
        qualification = self.data["days"].get(day, {}).get(cataloger_id)
        if qualification is None:
            return False
        qualification["active"] = False
        qualification["revoked_at"] = now_iso()
        self.doc.save()
        return True

    def qualification(self, cataloger_id: str, day: str) -> Optional[dict]:
        q = self.data["days"].get(day, {}).get(cataloger_id)
        return dict(q) if q else None

    def is_authorized(self, cataloger_id: str, day: str) -> bool:
        q = self.qualification(cataloger_id, day)
        return bool(q and q.get("active"))

    def authorized(self, day: str) -> List[dict]:
        return sorted(
            (dict(q) for q in self.data["days"].get(day, {}).values() if q.get("active")),
            key=lambda q: q["cataloger_id"],
        )


# ---------------------------------------------------------------------------
# 哈希链审计记载
# ---------------------------------------------------------------------------


class AuditLog:
    """只追加、带哈希链的可查记载（已接件 / 退审 / 已更正 / 闸门拒绝）。"""

    GENESIS = "0" * 64

    def __init__(self, doc: JsonDoc):
        self.doc = doc
        self.data = doc.data.setdefault("audit", {"records": []})

    @staticmethod
    def record_hash(record: dict) -> str:
        body = {k: v for k, v in record.items() if k != "hash"}
        return hashlib.sha256(canon(body)).hexdigest()

    def append(self, kind: str, code: str, *, day: str, operator: str,
              ts: Optional[str] = None, commission_id: Optional[str] = None,
              result_id: Optional[str] = None, item_id: Optional[str] = None,
              revision_id: Optional[str] = None, detail: Optional[dict] = None) -> dict:
        records = self.data["records"]
        prev_hash = records[-1]["hash"] if records else self.GENESIS
        record = {
            "seq": len(records) + 1,
            "ts": ts or now_iso(),
            "kind": kind,
            "code": code,
            "day": day,
            "operator": operator,
            "commission_id": commission_id,
            "result_id": result_id,
            "item_id": item_id,
            "revision_id": revision_id,
            "detail": detail or {},
            "prev_hash": prev_hash,
        }
        record["hash"] = self.record_hash(record)
        records.append(record)
        self.doc.save()
        return dict(record)

    def verify_chain(self) -> bool:
        prev = self.GENESIS
        for record in self.data["records"]:
            if record.get("prev_hash") != prev:
                return False
            if record.get("hash") != self.record_hash(record):
                return False
            prev = record["hash"]
        return True

    def query(self, *, kind: Optional[str] = None, commission_id: Optional[str] = None,
              item_id: Optional[str] = None, day: Optional[str] = None,
              operator: Optional[str] = None) -> List[dict]:
        out = []
        for rec in self.data["records"]:
            if kind is not None and rec.get("kind") != kind:
                continue
            if commission_id is not None and rec.get("commission_id") != commission_id:
                continue
            if item_id is not None and rec.get("item_id") != item_id:
                continue
            if day is not None and rec.get("day") != day:
                continue
            if operator is not None and rec.get("operator") != operator:
                continue
            out.append(dict(rec))
        return out

    def all(self) -> List[dict]:
        return [dict(r) for r in self.data["records"]]


# ---------------------------------------------------------------------------
# 一班一次修订槽
# ---------------------------------------------------------------------------


class RevisionSlots:
    """``(commission_id, shift_day) -> 已发出的唯一修订``。"""

    def __init__(self, doc: JsonDoc):
        self.doc = doc
        self.data = doc.data.setdefault("revision_slots", {})

    @staticmethod
    def slot_key(commission_id: str, day: str) -> str:
        return "%s@%s" % (commission_id, day)

    def get(self, commission_id: str, day: str) -> Optional[dict]:
        rec = self.data.get(self.slot_key(commission_id, day))
        return dict(rec) if rec else None

    def claim(self, commission_id: str, day: str, *, revision_id: str,
              items_hash: str, operator: str, ts: str) -> dict:
        key = self.slot_key(commission_id, day)
        if key in self.data:
            raise RevisionLimit("该委托本班已发过一次修订：%s" % self.data[key].get("revision_id"))
        record = {
            "revision_id": revision_id,
            "items_hash": items_hash,
            "operator": operator,
            "at": ts,
        }
        self.data[key] = record
        self.doc.save()
        return dict(record)


# ---------------------------------------------------------------------------
# 导入端收件结果
# ---------------------------------------------------------------------------


@dataclass
class IntakeOutcome:
    decision: str                     # "processed" | "rejected"
    code: str                         # ok 或整单拒绝原因码
    day: str
    cataloger_id: str
    revision_id: Optional[str] = None
    accepted: List[str] = field(default_factory=list)
    corrected: List[str] = field(default_factory=list)
    returned: List[dict] = field(default_factory=list)
    records: List[dict] = field(default_factory=list)
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.decision == "processed"

    def to_dict(self) -> dict:
        return {
            "decision": self.decision,
            "code": self.code,
            "day": self.day,
            "cataloger_id": self.cataloger_id,
            "revision_id": self.revision_id,
            "accepted": list(self.accepted),
            "corrected": list(self.corrected),
            "returned": list(self.returned),
            "records": self.records,
            "message": self.message,
        }


# ---------------------------------------------------------------------------
# 资料馆导入端门面
# ---------------------------------------------------------------------------


class ArchiveDesk:
    """资料馆当班导入端：核验复勘结果 + 当日权限，处理三类变化并留痕。"""

    def __init__(self, doc: JsonDoc, bureau_key: bytes, cutoff: str = SHIFT_CUTOFF):
        self.doc = doc
        self.bureau_key = bureau_key
        self.cutoff = cutoff
        self.catalog = ArchiveCatalog(doc)
        self.roster = IntakeRoster(doc)
        self.audit = AuditLog(doc)
        self.slots = RevisionSlots(doc)

    @classmethod
    def open(cls, workdir: str, bureau_key: bytes, cutoff: str = SHIFT_CUTOFF) -> "ArchiveDesk":
        """打开工作目录下的资料馆账本（``archive.json``）。"""
        os.makedirs(workdir, exist_ok=True)
        doc = JsonDoc(JsonStore(os.path.join(workdir, "archive.json")))
        return cls(doc, bureau_key, cutoff=cutoff)

    # -- 主入口 -------------------------------------------------------------
    def intake(
        self,
        commission: CorrectionCommission,
        result: RereviewResult,
        cataloger_id: str,
        now: Optional[str] = None,
        *,
        revision_id: Optional[str] = None,
        extra_items: Optional[List[CorrectionItem]] = None,
    ) -> IntakeOutcome:
        """消费一份真实复勘结果完成当日收件。

        ``extra_items`` 用于演练/闸门测试：当班试图把委托之外的更正夹带进本次
        修订（超出更正权利），整单按 ``outside_commission`` 退审留痕，不占修订槽。
        """
        ts = now or now_iso()
        dt = parse_dt(ts)
        day = dt.date().isoformat()
        new_records: List[dict] = []

        def log(kind: str, code: str, **kwargs) -> dict:
            rec = self.audit.append(
                kind, code, day=day, operator=cataloger_id, ts=ts,
                commission_id=commission.commission_id,
                result_id=result.result_id if result is not None else None,
                **kwargs,
            )
            new_records.append(rec)
            return rec

        def reject(code: str, message: str, detail: Optional[dict] = None) -> IntakeOutcome:
            log(KIND_RETURNED, code, detail=detail or {})
            return IntakeOutcome(
                decision="rejected", code=code, day=day, cataloger_id=cataloger_id,
                records=list(new_records), message=message,
            )

        comm_items = {i.item_id: i for i in commission.items}
        comm_keys = {i.key for i in commission.items}

        # 0) 夹带委托之外的条目 = 超出更正权利。
        if extra_items:
            bad = [
                i.item_id for i in extra_items
                if i.item_id not in comm_items or i.key not in comm_keys
            ]
            if bad:
                return reject(
                    "outside_commission",
                    "本次修订夹带了委托覆盖之外的更正条目 %s，超出更正权利，整单退审。" % bad,
                    {"extra_item_ids": bad, "commission_item_ids": sorted(comm_items)},
                )

        # 1) 单据真实性与哈希绑定。
        if not verify_office_seal(commission, self.bureau_key):
            return reject("signature_invalid", "委托公章封签核验失败，拒绝导入。", {"stage": "commission"})
        if result is None or not result.verify(self.bureau_key):
            return reject("result_invalid", "复勘结果签名核验失败，拒绝导入。", {"stage": "rereview"})
        if result.commission_hash != commission.commission_hash():
            return reject(
                "hash_link_mismatch",
                "复勘结果绑定的委托哈希与当前委托不一致，拒绝导入。",
                {"result_commission_hash": result.commission_hash,
                 "actual_commission_hash": commission.commission_hash()},
            )
        result_items = {r.item_id: r for r in result.items}
        if set(result_items) != set(comm_items):
            return reject(
                "result_scope_mismatch",
                "复勘条目集合与委托条目集合不一致，拒绝导入。",
                {"commission_items": sorted(comm_items), "result_items": sorted(result_items)},
            )

        # 2) 班次与有效期（错过本班的显式后果）。
        #    收件权限与"一班一次修订"都按【处理日】管理；委托的 shift_day 是
        #    交车人签单时约定的本班。处理日晚于约定日但仍在有效期与当日截止前
        #    的，属于跨班受理（错过本班后的次班补救），放行并在记载中标注
        #    cross_shift；超过当日截止或委托有效期则明确退审。
        cross_shift = day != commission.shift_day
        if not commission.within_validity(ts):
            return reject(
                "commission_expired",
                "委托在 %s 已超出有效期限（%s ~ %s），本次不能受理。"
                % (ts, commission.valid_from, commission.valid_until),
                {"valid_from": commission.valid_from, "valid_until": commission.valid_until,
                 "processing_day": day, "shift_day": commission.shift_day},
            )
        if dt.strftime("%H:%M") > self.cutoff:
            return reject(
                "shift_closed",
                "已过%s当日收件截止 %s（当前 %s），本次修订错过本班，只能按下一班"
                "凭仍有效的委托重新复勘受理。"
                % (day, self.cutoff, dt.strftime("%H:%M")),
                {"cutoff": self.cutoff, "current_time": dt.strftime("%H:%M"),
                 "processing_day": day, "shift_day": commission.shift_day},
            )

        # 3) 当日收件权限（可被单独撤销）。
        if not self.roster.is_authorized(cataloger_id, day):
            authorized = [q["cataloger_id"] for q in self.roster.authorized(day)]
            qualification = self.roster.qualification(cataloger_id, day)
            return reject(
                "cataloger_unqualified",
                "编目人 %s 在 %s 的接收资格无效%s，不能继续处理；当日仍可处理的编目人：%s。"
                % (cataloger_id, day,
                   "（已被单独撤销）" if qualification and not qualification.get("active") else "（未授权）",
                   authorized or "无"),
                {"cataloger_id": cataloger_id, "day": day,
                 "qualification": qualification, "authorized_today": authorized},
            )

        # 4) 一班一次修订。
        slot = self.slots.get(commission.commission_id, day)
        if slot is not None:
            return reject(
                "revision_already_used",
                "该委托在本班（%s）已经发出过一次修订 %s；当班只能发一次修订，重复发件退审留痕。"
                % (day, slot["revision_id"]),
                {"existing_revision_id": slot["revision_id"], "existing_operator": slot.get("operator")},
            )

        # 5) 版本围栏：馆内目录必须就是复勘的当前版本。
        if self.catalog.fingerprint != result.version_now.get("fingerprint"):
            return reject(
                "version_drift",
                "馆内目录版本与复勘结果的当前版本不一致（复勘后材料可能又变动），"
                "请用同批快照重新导入并复勘。",
                {"catalog_fingerprint": self.catalog.fingerprint,
                 "result_fingerprint": result.version_now.get("fingerprint")},
            )

        # 6) 逐条处理三类变化。
        accepted_ids: List[str] = []
        corrected_ids: List[str] = []
        returned_items: List[dict] = []
        planned: List[tuple] = []

        rev_id = revision_id or (
            "REV-%s-%s" % (day.replace("-", ""),
                           hashlib.sha256(commission.commission_id.encode("utf-8")).hexdigest()[:8])
        )

        for item in commission.items:
            ri = result_items[item.item_id]
            if ri.verdict != "eligible" or not ri.eligible:
                log(
                    KIND_RETURNED, ri.code, item_id=item.item_id,
                    detail={
                        "reason": ri.reason,
                        "context": item.context, "target": item.target,
                        "covered_sources": ri.covered_sources,
                        "remaining_sources": ri.remaining_sources,
                        "current_support": ri.current_support,
                        "baseline_support": ri.baseline_support,
                        "version_drift": result.version_drift,
                    },
                )
                returned_items.append({"item_id": item.item_id, "code": ri.code, "reason": ri.reason})
                continue
            planned.append((item, ri))
            log(
                KIND_ACCEPTED, "intake_accepted", item_id=item.item_id, revision_id=rev_id,
                detail={
                    "context": item.context, "target": item.target,
                    "corrected": item.corrected,
                    "reason": ri.reason,
                    "remaining_sources": ri.remaining_sources,
                    "current_support": ri.current_support,
                    "cross_shift": cross_shift,
                    "planned_shift_day": commission.shift_day,
                },
            )
            accepted_ids.append(item.item_id)

        if planned:
            items_hash = hashlib.sha256(
                canon([i.to_dict() for i, _ in planned])
            ).hexdigest()
            # 修订槽在真正应用前占用：本班仅此一次。
            self.slots.claim(
                commission.commission_id, day,
                revision_id=rev_id, items_hash=items_hash,
                operator=cataloger_id, ts=ts,
            )
            for item, ri in planned:
                corr = self.catalog.apply_correction(
                    item, revision_id=rev_id, operator=cataloger_id, at=ts
                )
                log(
                    KIND_CORRECTED, "correction_applied", item_id=item.item_id,
                    revision_id=rev_id,
                    detail={
                        "context": item.context,
                        "before": corr["before"], "after": corr["after"],
                        "count": corr["count"], "sources": corr["sources"],
                        "reason": ri.reason,
                    },
                )
                corrected_ids.append(item.item_id)

        if not planned:
            message = "全部 %d 条均未通过复勘，已逐条退审；本班未发出修订。" % len(commission.items)
        elif returned_items:
            message = (
                "本次修订 %s 受理并更正 %d 条；另有 %d 条复勘不通过已退审：%s。"
                % (rev_id, len(corrected_ids), len(returned_items),
                   [r["item_id"] for r in returned_items])
            )
        else:
            message = "本次修订 %s 的 %d 条更正全部接件并在馆内生效。" % (rev_id, len(corrected_ids))

        return IntakeOutcome(
            decision="processed", code="ok", day=day, cataloger_id=cataloger_id,
            revision_id=rev_id if planned else None,
            accepted=accepted_ids, corrected=corrected_ids,
            returned=returned_items, records=list(new_records), message=message,
        )

    # -- 查询（真实业务入口的"看板"数据） ----------------------------------
    def commission_view(self, commission: CorrectionCommission,
                        result: Optional[RereviewResult] = None) -> dict:
        """组装一份委托的业务看板：委托、复勘、馆内生效状态、记载、修订槽、可处理人。"""
        cid = commission.commission_id
        day = commission.shift_day
        if result is None:
            # 由调用方（CLI/场景）把整理处簿里的最新结果传入；此处不强依赖簿。
            result = None
        item_views = []
        for item in commission.items:
            ri = result.item(item.item_id) if result else None
            rec = self.catalog.correction_record(item.item_id)
            item_views.append({
                "item_id": item.item_id,
                "usage": ("%s %s" % (item.context, item.target)).strip(),
                "correction": "%s -> %s" % (item.target, item.corrected),
                "rereview": None if ri is None else {
                    "verdict": ri.verdict, "code": ri.code, "reason": ri.reason,
                    "eligible": ri.eligible,
                    "remaining_sources": ri.remaining_sources,
                    "current_support": ri.current_support,
                },
                "archive": {
                    "effective": self.catalog.is_effective(item.item_id),
                    "correction_record": rec,
                    "old_entry_status": (self.catalog.get(item.context, item.target) or {}).get("status"),
                    "new_entry": self.catalog.get(item.context, item.corrected),
                },
            })
        return {
            "commission": commission.to_dict(),
            "latest_result": result.to_dict() if result else None,
            "items": item_views,
            "audit": self.audit.query(commission_id=cid),
            "audit_chain_valid": self.audit.verify_chain(),
            "revision_slot": self.slots.get(cid, day),
            "authorized_today": self.roster.authorized(day),
        }

    def who_can_process(self, day: str) -> List[dict]:
        return self.roster.authorized(day)
