"""材料整理模块：可核对的更正委托与版本复勘。

业务背景（图书车 → 资料馆）
---------------------------
流动图书车的合成词材料来自若干"词库来源"（对应 synth_ime 里的成员）。
交车人（委托方）签一份**更正委托**，授权整理人员把指定的词用例改成更正形式，
再由资料馆导入端受理。受托人能改的稿件不是固定的：某个待改词用例是否仍属于
委托覆盖的"使用部分"，取决于签单时登记的来源在复勘时是否仍在贡献该用例——
这正是 :mod:`synth_ime.engine` 的退出计数语义：

* 同一 ``(上下文, 词)`` 被两个来源支持时，合并计数为 2；一个来源交还/退出后
  计数减为 1，该词用例仍在覆盖内（旧例见 ``scripts/inspect_shared_word.py``）；
* 若委托登记的全部覆盖来源都已交还（即使出现了新来源），该用例已不属于本委托
  覆盖的使用部分，复勘必须判退，不能借新来源"续命"委托权利。

本模块只做整理侧的三件事，全部纯标准库、可核对：

1. :class:`CorrectionCommission` —— 签单的更正委托。委托条目是精确到
   ``(context, target) -> corrected`` 的词用例；签单时附带当时材料版本指纹与
   每条目的来源支持基线；交车人用其签单令牌做客户端 HMAC 签认，整理处用业务
   公章密钥对整份委托再封一层 HMAC，资料馆凭共享公章密钥即可核对。
2. :func:`build_coverage` / :class:`MaterialSnapshot` —— 从真实 :class:`Device`
   构建"词用例 → 各来源计数"的覆盖索引与版本快照（整理处持有设备密钥，可解密
   各来源收据；资料馆只拿到聚合条目，看不到句子明文）。
3. :class:`Rereviewer` / :class:`RereviewResult` —— 版本复勘：把委托基线与
   当前真实覆盖逐条比对，给出 ``eligible``（本次可受理）或 ``return``（退审，
   带机器可读原因）的签名结果。资料馆导入端只消费这份真实结果。

两种权利边界策略都实现，任务选定的运行策略是 **live-rereview（复勘时定受案
范围）**，见 :data:`POLICY_LIVE` 与 ``docs/`` 下的取舍说明。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from .engine import Device, JsonStore, MemoryStore, Store, sentence_transitions
from . import seal

# ---------------------------------------------------------------------------
# 常量与编码
# ---------------------------------------------------------------------------

BOOK_KIND = "cart-commission-book-v1"

CLIENT_SIG_DOMAIN = b"cart-client-signoff-v1"
COMMISSION_SIG_DOMAIN = b"cart-commission-seal-v1"
RESULT_SIG_DOMAIN = b"cart-rereview-seal-v1"

#: 委托策略：签单即锁定可改范围（锁定清单本身就是权利边界）。
POLICY_LOCKED = "locked-scope"
#: 委托策略（本任务选定）：复勘时凭仍有效的委托 + 当前真实内容确定可受理部分。
POLICY_LIVE = "live-rereview"
POLICIES = (POLICY_LOCKED, POLICY_LIVE)

# 复勘判定码。
VERDICT_ELIGIBLE = "eligible"
#: 当前材料里已不存在该词用例（所有来源、含公共底库都不再贡献）。
CODE_USAGE_ABSENT = "usage_absent"
#: 委托基线登记的覆盖来源已全部交还；新来源不在委托覆盖内。
CODE_COVERED_SOURCES_GONE = "covered_sources_gone"
#: 锁定范围策略下，条目不在签单锁定清单内（结构上不会发生，留作闸门码）。
CODE_NOT_IN_LOCKED_SCOPE = "not_in_locked_scope"

REVIEWER_ID = "cart-material-desk"


class OrganizeError(Exception):
    """材料整理模块的业务错误基类。"""


class CommissionError(OrganizeError):
    """委托无法核验或内容不合法。"""


def canon(obj) -> bytes:
    """确定性 JSON 编码：签名/哈希的唯一规范字节串。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(obj) -> str:
    return hashlib.sha256(canon(obj)).hexdigest()


def hmac_hex(key: bytes, domain: bytes, payload: dict) -> str:
    return hmac.new(key, domain + b"|" + canon(payload), hashlib.sha256).hexdigest()


def verify_hmac(key: bytes, domain: bytes, payload: dict, signature: Optional[str]) -> bool:
    if not signature:
        return False
    expected = hmac_hex(key, domain, payload)
    return hmac.compare_digest(expected, signature)


def client_signing_key(client_token: str) -> bytes:
    """交车人签单令牌 → 域分离 HMAC 密钥（与 engine 成员令牌同一 KDF 风格）。"""
    return hmac.new(
        client_token.encode("utf-8"), b"synthime-cart-client-v1", hashlib.sha256
    ).digest()


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def parse_dt(value: str) -> datetime:
    """解析 ISO 时间；演示与测试统一使用 naive 本地时间字符串。"""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def entry_key(context: str, target: str) -> str:
    """资料馆目录/覆盖索引里词用例的 JSON 安全键（合成词不含 ``|``）。"""
    return "%s|%s" % (context, target)


def split_entry_key(key: str) -> Tuple[str, str]:
    context, target = key.split("|", 1)
    return context, target


# ---------------------------------------------------------------------------
# 覆盖索引与材料版本快照
# ---------------------------------------------------------------------------

#: 覆盖索引类型：(context, target) -> {source_id: count}
CoverageIndex = Dict[Tuple[str, str], Dict[str, int]]


def build_coverage(device: Device) -> CoverageIndex:
    """从真实设备构建词用例的逐来源支持计数。

    公共底库以伪来源 ``"base"`` 计入（它不会因成员退出而消失）；每位在籍成员
    用其密封收据解密出的句子归因。整理处是设备密钥持有方，这一步是合法的整理
    操作；产出的快照只含聚合计数与来源伪名，不含句子明文。
    """
    coverage: CoverageIndex = {}

    def add_sentence(source_id: str, sentence: str) -> None:
        for (prev, nxt), count in sentence_transitions(sentence).items():
            row = coverage.setdefault((prev, nxt), {})
            row[source_id] = row.get(source_id, 0) + count

    for sentence in device.state.get("base", []):
        add_sentence("base", sentence)
    for mid in device.members():
        for sentence in device.member_sentences(mid):
            add_sentence(mid, sentence)
    return coverage


def coverage_support(coverage: CoverageIndex, context: str, target: str) -> Dict[str, int]:
    return dict(coverage.get((context, target), {}))


@dataclass(frozen=True)
class MaterialVersion:
    """材料版本身份：内容指纹 + 在籍成员纪元，外加整理处登记的单调序号。"""

    fingerprint: str
    member_epochs: Dict[str, int]
    seq: int = 0

    def to_dict(self) -> dict:
        return {
            "fingerprint": self.fingerprint,
            "member_epochs": dict(sorted(self.member_epochs.items())),
            "seq": self.seq,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "MaterialVersion":
        return cls(
            fingerprint=data["fingerprint"],
            member_epochs={k: int(v) for k, v in data.get("member_epochs", {}).items()},
            seq=int(data.get("seq", 0)),
        )


def device_fingerprint(device: Device) -> Tuple[str, Dict[str, int]]:
    """对合并计数表、公共底库与在籍成员纪元取指纹——任何学习/退出都会改变它。"""
    epochs = {mid: int(rec["epoch"]) for mid, rec in device.state.get("members", {}).items()}
    body = {
        "model": device._model,  # 同包内的真实合并计数（测试也直接比对它）
        "base": list(device.state.get("base", [])),
        "members": epochs,
    }
    return content_hash(body), epochs


@dataclass(frozen=True)
class MaterialSnapshot:
    """某一材料版本的完整词用例快照（资料馆导入的真实内容）。"""

    snapshot_id: str
    version: MaterialVersion
    created_at: str
    entries: List[dict]

    def entry(self, context: str, target: str) -> Optional[dict]:
        for ent in self.entries:
            if ent["context"] == context and ent["target"] == target:
                return ent
        return None

    def support(self, context: str, target: str) -> Dict[str, int]:
        ent = self.entry(context, target)
        return dict(ent["sources"]) if ent else {}

    def fingerprint(self) -> str:
        return self.version.fingerprint


def snapshot_from_coverage(
    coverage: CoverageIndex,
    version: MaterialVersion,
    *,
    created_at: Optional[str] = None,
    snapshot_id: Optional[str] = None,
) -> MaterialSnapshot:
    entries: List[dict] = []
    for (context, target), sources in sorted(coverage.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        sources = {s: c for s, c in sorted(sources.items()) if c > 0}
        if not sources:
            continue
        entries.append(
            {
                "context": context,
                "target": target,
                "count": sum(sources.values()),
                "sources": sources,
            }
        )
    return MaterialSnapshot(
        snapshot_id=snapshot_id or ("SNP-" + version.fingerprint[:12]),
        version=version,
        created_at=created_at or now_iso(),
        entries=entries,
    )


# ---------------------------------------------------------------------------
# 更正委托
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CorrectionItem:
    """一条可核对的更正：把 ``context`` 用法下的 ``target`` 改为 ``corrected``。"""

    item_id: str
    context: str
    target: str
    corrected: str
    note: str = ""

    def __post_init__(self) -> None:
        if not self.item_id:
            raise CommissionError("更正条目缺少 item_id")
        if not self.context and self.context != "":
            raise CommissionError("context 非法")
        if not self.target or not self.corrected:
            raise CommissionError("更正条目必须有原词与更正词")
        if self.target == self.corrected:
            raise CommissionError("更正词与原词相同：%r" % self.target)

    @property
    def key(self) -> Tuple[str, str]:
        return (self.context, self.target)

    @property
    def key_string(self) -> str:
        return entry_key(self.context, self.target)

    def to_dict(self) -> dict:
        return {
            "item_id": self.item_id,
            "context": self.context,
            "target": self.target,
            "corrected": self.corrected,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CorrectionItem":
        return cls(
            item_id=data["item_id"],
            context=data.get("context", ""),
            target=data["target"],
            corrected=data["corrected"],
            note=data.get("note", ""),
        )


@dataclass
class CorrectionCommission:
    """一份签单的更正委托（含签单基线与双层签名）。

    签名分层：

    * ``client_sig`` —— 交车人凭签单令牌对**委托内容**（条目+期限+策略）的
      HMAC 签认，证明"交车人签单"；
    * ``office_sig`` —— 整理处用与资料馆共享的业务公章密钥对**含基线调查的整份
      委托**的 HMAC 封签，资料馆据此核对来源与完整性。
    """

    commission_id: str
    client: str
    client_ref: str
    receipt_id: str
    signed_at: str
    shift_day: str
    valid_from: str
    valid_until: str
    policy: str
    items: List[CorrectionItem]
    base_version: dict
    baseline_coverage: Dict[str, dict]
    client_sig: str = ""
    office_sig: str = ""
    signoff_method: str = "client-token-hmac-v1"

    # -- 序列化 -------------------------------------------------------------
    def client_payload(self) -> dict:
        """交车人签认的委托内容（不含整理处后来附加的基线）。"""
        return {
            "commission_id": self.commission_id,
            "client": self.client,
            "client_ref": self.client_ref,
            "receipt_id": self.receipt_id,
            "signed_at": self.signed_at,
            "shift_day": self.shift_day,
            "valid_from": self.valid_from,
            "valid_until": self.valid_until,
            "policy": self.policy,
            "items": [i.to_dict() for i in self.items],
        }

    def office_payload(self) -> dict:
        """整理处封签的整份记录（``office_sig`` 自身置空）。"""
        data = self.to_dict()
        data["office_sig"] = ""
        return data

    def to_dict(self) -> dict:
        return {
            "commission_id": self.commission_id,
            "client": self.client,
            "client_ref": self.client_ref,
            "receipt_id": self.receipt_id,
            "signed_at": self.signed_at,
            "shift_day": self.shift_day,
            "valid_from": self.valid_from,
            "valid_until": self.valid_until,
            "policy": self.policy,
            "items": [i.to_dict() for i in self.items],
            "base_version": self.base_version,
            "baseline_coverage": self.baseline_coverage,
            "client_sig": self.client_sig,
            "office_sig": self.office_sig,
            "signoff_method": self.signoff_method,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CorrectionCommission":
        return cls(
            commission_id=data["commission_id"],
            client=data["client"],
            client_ref=data.get("client_ref", ""),
            receipt_id=data.get("receipt_id", ""),
            signed_at=data["signed_at"],
            shift_day=data["shift_day"],
            valid_from=data["valid_from"],
            valid_until=data["valid_until"],
            policy=data.get("policy", POLICY_LIVE),
            items=[CorrectionItem.from_dict(d) for d in data.get("items", [])],
            base_version=data.get("base_version", {}),
            baseline_coverage=data.get("baseline_coverage", {}),
            client_sig=data.get("client_sig", ""),
            office_sig=data.get("office_sig", ""),
            signoff_method=data.get("signoff_method", "client-token-hmac-v1"),
        )

    def item(self, item_id: str) -> Optional[CorrectionItem]:
        return next((i for i in self.items if i.item_id == item_id), None)

    def commission_hash(self) -> str:
        """对最终封签记录取哈希，供复勘结果与资料馆做哈希链绑定。"""
        return content_hash(self.to_dict())

    def within_validity(self, at: str) -> bool:
        return self.valid_from <= at <= self.valid_until  # 同格式 ISO 可字典序比较


def verify_client_signoff(commission: CorrectionCommission, client_token: str) -> bool:
    return verify_hmac(
        client_signing_key(client_token),
        CLIENT_SIG_DOMAIN,
        commission.client_payload(),
        commission.client_sig,
    )


def verify_office_seal(commission: CorrectionCommission, bureau_key: bytes) -> bool:
    return verify_hmac(bureau_key, COMMISSION_SIG_DOMAIN, commission.office_payload(), commission.office_sig)


# ---------------------------------------------------------------------------
# 复勘结果
# ---------------------------------------------------------------------------


@dataclass
class RereviewItem:
    """单条委托的复勘判定。"""

    item_id: str
    context: str
    target: str
    corrected: str
    eligible: bool
    verdict: str          # "eligible" 或 "return"
    code: str             # in_coverage / covered_sources_gone / usage_absent / ...
    reason: str           # 给整理人员/资料馆看的中文说明
    policy: str
    covered_sources: List[str]
    remaining_sources: List[str]
    current_support: Dict[str, int]
    baseline_support: Dict[str, int]
    baseline_total: int
    current_total: int

    def to_dict(self) -> dict:
        return {
            "item_id": self.item_id,
            "context": self.context,
            "target": self.target,
            "corrected": self.corrected,
            "eligible": self.eligible,
            "verdict": self.verdict,
            "code": self.code,
            "reason": self.reason,
            "policy": self.policy,
            "covered_sources": self.covered_sources,
            "remaining_sources": self.remaining_sources,
            "current_support": dict(sorted(self.current_support.items())),
            "baseline_support": dict(sorted(self.baseline_support.items())),
            "baseline_total": self.baseline_total,
            "current_total": self.current_total,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RereviewItem":
        return cls(**{k: data[k] for k in (
            "item_id", "context", "target", "corrected", "eligible", "verdict", "code",
            "reason", "policy", "covered_sources", "remaining_sources",
            "current_support", "baseline_support", "baseline_total", "current_total",
        )})


@dataclass
class RereviewResult:
    """版本复勘的真实结果，整理处签名后交给资料馆导入端消费。"""

    result_id: str
    commission_id: str
    commission_hash: str
    reviewed_at: str
    reviewer: str
    policy: str
    within_validity: bool
    version_at_signing: dict
    version_now: dict
    version_drift: bool
    items: List[RereviewItem]
    eligible_item_ids: List[str]
    signature: str = ""

    def signed_payload(self) -> dict:
        data = self.to_dict()
        data["signature"] = ""
        return data

    def to_dict(self) -> dict:
        return {
            "result_id": self.result_id,
            "commission_id": self.commission_id,
            "commission_hash": self.commission_hash,
            "reviewed_at": self.reviewed_at,
            "reviewer": self.reviewer,
            "policy": self.policy,
            "within_validity": self.within_validity,
            "version_at_signing": self.version_at_signing,
            "version_now": self.version_now,
            "version_drift": self.version_drift,
            "items": [i.to_dict() for i in self.items],
            "eligible_item_ids": list(self.eligible_item_ids),
            "signature": self.signature,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RereviewResult":
        return cls(
            result_id=data["result_id"],
            commission_id=data["commission_id"],
            commission_hash=data["commission_hash"],
            reviewed_at=data["reviewed_at"],
            reviewer=data.get("reviewer", REVIEWER_ID),
            policy=data.get("policy", POLICY_LIVE),
            within_validity=bool(data.get("within_validity", True)),
            version_at_signing=data.get("version_at_signing", {}),
            version_now=data.get("version_now", {}),
            version_drift=bool(data.get("version_drift", False)),
            items=[RereviewItem.from_dict(d) for d in data.get("items", [])],
            eligible_item_ids=list(data.get("eligible_item_ids", [])),
            signature=data.get("signature", ""),
        )

    def sign(self, bureau_key: bytes) -> "RereviewResult":
        self.signature = hmac_hex(bureau_key, RESULT_SIG_DOMAIN, self.signed_payload())
        return self

    def verify(self, bureau_key: bytes) -> bool:
        return verify_hmac(bureau_key, RESULT_SIG_DOMAIN, self.signed_payload(), self.signature)

    def item(self, item_id: str) -> Optional[RereviewItem]:
        return next((i for i in self.items if i.item_id == item_id), None)


# ---------------------------------------------------------------------------
# 委托登记簿（持久化）
# ---------------------------------------------------------------------------


class CommissionBook:
    """委托与复勘结果的可查登记簿（JSON 原子落盘；内存版供测试）。"""

    def __init__(self, store: Optional[Store] = None):
        self.store = store or MemoryStore()
        raw = self.store.load()
        if isinstance(raw, dict) and raw.get("kind") == BOOK_KIND:
            self.data = raw
        else:
            self.data = {
                "kind": BOOK_KIND,
                "commissions": {},
                "results": {},
                "version_seq": 0,
                "events": [],
            }

    def save(self) -> None:
        self.store.save(self.data)

    def tick_version_seq(self) -> int:
        self.data["version_seq"] = int(self.data.get("version_seq", 0)) + 1
        self.save()
        return self.data["version_seq"]

    def put_commission(self, commission: CorrectionCommission) -> None:
        self.data["commissions"][commission.commission_id] = commission.to_dict()
        self.data["events"].append(
            {"at": now_iso(), "type": "commission_signed", "commission_id": commission.commission_id,
             "receipt_id": commission.receipt_id, "client": commission.client}
        )
        self.save()

    def get_commission_dict(self, commission_id: str) -> Optional[dict]:
        return self.data["commissions"].get(commission_id)

    def commission(self, commission_id: str) -> CorrectionCommission:
        raw = self.get_commission_dict(commission_id)
        if raw is None:
            raise CommissionError("委托不存在：%s" % commission_id)
        return CorrectionCommission.from_dict(raw)

    def list_commissions(self) -> List[str]:
        return sorted(self.data["commissions"])

    def put_result(self, result: RereviewResult) -> None:
        self.data["results"][result.result_id] = result.to_dict()
        self.data["events"].append(
            {"at": result.reviewed_at, "type": "rereview", "result_id": result.result_id,
             "commission_id": result.commission_id,
             "eligible": list(result.eligible_item_ids)}
        )
        self.save()

    def result(self, result_id: str) -> RereviewResult:
        raw = self.data["results"].get(result_id)
        if raw is None:
            raise CommissionError("复勘结果不存在：%s" % result_id)
        return RereviewResult.from_dict(raw)

    def latest_result_for(self, commission_id: str) -> Optional[RereviewResult]:
        matches = [
            RereviewResult.from_dict(d)
            for d in self.data["results"].values()
            if d.get("commission_id") == commission_id
        ]
        if not matches:
            return None
        return sorted(matches, key=lambda r: r.reviewed_at + r.result_id)[-1]

    def events(self) -> List[dict]:
        return list(self.data.get("events", []))


# ---------------------------------------------------------------------------
# 整理处门面
# ---------------------------------------------------------------------------


class OrganizerOffice:
    """图书车材料整理处：持有真实设备、委托簿与业务公章密钥。

    业务公章密钥由整理处与资料馆导入端共享（演示部署放在工作目录
    ``office.key``，权限等价于双方的对接密钥）；交车人签单令牌只在签单时
    出现，签后联系不上也不影响复勘——委托本身已带可核对的双层签名与基线。
    """

    def __init__(self, device: Device, book: CommissionBook, bureau_key: bytes,
                 reviewer: str = REVIEWER_ID):
        self.device = device
        self.book = book
        self.bureau_key = bureau_key
        self.reviewer = reviewer

    @classmethod
    def open(cls, workdir: str, bureau_key: Optional[bytes] = None) -> "OrganizerOffice":
        """从工作目录打开/初始化整理处（设备状态、委托簿、公章密钥）。"""
        os.makedirs(workdir, exist_ok=True)
        key_path = os.path.join(workdir, "office.key")
        if bureau_key is not None:
            key = bureau_key
        elif os.path.exists(key_path):
            with open(key_path, "rb") as fh:
                key = fh.read()
        else:
            key = seal.new_key()
            with open(key_path, "wb") as fh:
                fh.write(key)
        device = Device(JsonStore(os.path.join(workdir, "cart-device.json")))
        book = CommissionBook(JsonStore(os.path.join(workdir, "office.json")))
        return cls(device, book, key)

    # -- 版本与快照 ---------------------------------------------------------
    def current_version(self, *, seq: Optional[int] = None) -> MaterialVersion:
        fingerprint, epochs = device_fingerprint(self.device)
        if seq is None:
            seq = int(self.book.data.get("version_seq", 0))
        return MaterialVersion(fingerprint=fingerprint, member_epochs=epochs, seq=seq)

    def snapshot(self, *, created_at: Optional[str] = None) -> MaterialSnapshot:
        seq = self.book.tick_version_seq()
        version = self.current_version(seq=seq)
        return snapshot_from_coverage(
            build_coverage(self.device), version, created_at=created_at
        )

    # -- 签委托 -------------------------------------------------------------
    def sign_commission(
        self,
        *,
        client: str,
        client_token: str,
        receipt_id: str,
        items: Iterable[CorrectionItem],
        shift_day: str,
        valid_from: str,
        valid_until: str,
        signed_at: Optional[str] = None,
        policy: str = POLICY_LIVE,
        commission_id: Optional[str] = None,
    ) -> CorrectionCommission:
        if policy not in POLICIES:
            raise CommissionError("未知委托策略：%r" % policy)
        item_list = list(items)
        if not item_list:
            raise CommissionError("更正委托至少包含一条更正")
        ids = [i.item_id for i in item_list]
        if len(set(ids)) != len(ids):
            raise CommissionError("更正条目 id 重复：%s" % ids)

        signed_at = signed_at or now_iso()
        commission_id = commission_id or (
            "CMM-" + hashlib.sha256(os.urandom(12)).hexdigest()[:12]
        )
        version = self.current_version()
        coverage = build_coverage(self.device)

        # 签单时逐条登记"委托覆盖的使用部分"基线：哪些来源在哪个版本支持它。
        baseline: Dict[str, dict] = {}
        for item in item_list:
            sources = coverage_support(coverage, item.context, item.target)
            baseline[item.item_id] = {
                "context": item.context,
                "target": item.target,
                "sources": {s: c for s, c in sorted(sources.items())},
                "total": sum(sources.values()),
                "version_fingerprint": version.fingerprint,
            }

        commission = CorrectionCommission(
            commission_id=commission_id,
            client=client,
            client_ref="clt" + seal.token_hash(client_token)[:12],
            receipt_id=receipt_id,
            signed_at=signed_at,
            shift_day=shift_day,
            valid_from=valid_from,
            valid_until=valid_until,
            policy=policy,
            items=item_list,
            base_version=version.to_dict(),
            baseline_coverage=baseline,
        )
        commission.client_sig = hmac_hex(
            client_signing_key(client_token), CLIENT_SIG_DOMAIN, commission.client_payload()
        )
        commission.office_sig = hmac_hex(
            self.bureau_key, COMMISSION_SIG_DOMAIN, commission.office_payload()
        )
        self.book.put_commission(commission)
        return commission

    def verify_commission(self, commission: CorrectionCommission) -> bool:
        return verify_office_seal(commission, self.bureau_key)

    # -- 复勘 ---------------------------------------------------------------
    def rereview(
        self,
        commission: CorrectionCommission,
        *,
        reviewed_at: Optional[str] = None,
        snapshot: Optional[MaterialSnapshot] = None,
    ) -> RereviewResult:
        """对一份已签委托做版本复勘，返回签名结果并登记到委托簿。

        ``snapshot`` 可传入本次复勘同批构建的快照（资料馆导入的就是它）；不传则
        从当前真实设备重新构建。复勘只依据真实覆盖与委托基线，不依赖交车人在场。
        """
        if not self.verify_commission(commission):
            raise CommissionError("委托公章封签校验失败，拒绝复勘：%s" % commission.commission_id)

        reviewed_at = reviewed_at or now_iso()
        if snapshot is None:
            snapshot = self.snapshot(created_at=reviewed_at)
        current_version = snapshot.version
        coverage = {
            (e["context"], e["target"]): dict(e["sources"]) for e in snapshot.entries
        }

        base_fp = commission.base_version.get("fingerprint", "")
        drift = base_fp != current_version.fingerprint
        within_validity = commission.within_validity(reviewed_at)

        reviewed_items: List[RereviewItem] = []
        eligible_ids: List[str] = []
        for item in commission.items:
            base = commission.baseline_coverage.get(item.item_id, {})
            baseline_sources = dict(base.get("sources", {}))
            covered_sources = sorted(baseline_sources.keys())
            current_sources = coverage_support(coverage, item.context, item.target)
            remaining = sorted(s for s in covered_sources if current_sources.get(s, 0) > 0)
            baseline_total = int(base.get("total", sum(baseline_sources.values())))
            current_total = sum(current_sources.values())

            eligible, code, reason = self._adjudicate(
                commission.policy,
                item,
                covered_sources=covered_sources,
                remaining=remaining,
                current_sources=current_sources,
                current_total=current_total,
                within_validity=within_validity,
            )
            ri = RereviewItem(
                item_id=item.item_id,
                context=item.context,
                target=item.target,
                corrected=item.corrected,
                eligible=eligible,
                verdict=VERDICT_ELIGIBLE if eligible else "return",
                code=code,
                reason=reason,
                policy=commission.policy,
                covered_sources=covered_sources,
                remaining_sources=remaining,
                current_support=current_sources,
                baseline_support=baseline_sources,
                baseline_total=baseline_total,
                current_total=current_total,
            )
            reviewed_items.append(ri)
            if eligible:
                eligible_ids.append(item.item_id)

        result = RereviewResult(
            result_id="RR-" + hashlib.sha256(
                (commission.commission_id + reviewed_at + content_hash(
                    [i.to_dict() for i in reviewed_items]
                )).encode("utf-8")
            ).hexdigest()[:12],
            commission_id=commission.commission_id,
            commission_hash=commission.commission_hash(),
            reviewed_at=reviewed_at,
            reviewer=self.reviewer,
            policy=commission.policy,
            within_validity=within_validity,
            version_at_signing=commission.base_version,
            version_now=current_version.to_dict(),
            version_drift=drift,
            items=reviewed_items,
            eligible_item_ids=eligible_ids,
        ).sign(self.bureau_key)
        self.book.put_result(result)
        return result

    @staticmethod
    def _adjudicate(
        policy: str,
        item: CorrectionItem,
        *,
        covered_sources: List[str],
        remaining: List[str],
        current_sources: Dict[str, int],
        current_total: int,
        within_validity: bool,
    ) -> Tuple[bool, str, str]:
        where = "%s 用法下的 %s" % (item.context or "句首", item.target)
        if not within_validity:
            return False, "commission_expired", "委托已过有效期限，本次不能受理（需重新委托）。"

        if policy == POLICY_LOCKED:
            # 锁定范围策略：签单清单即权利边界；复勘只核对委托有效与条目在册，
            # 来源变化作为版本漂移留痕，不缩减已锁定的更正权利。
            return True, "in_coverage_locked", (
                "委托签单时已锁定可改范围；%s 在锁定清单内，按锁定范围受理。" % where
            )

        # LIVE 策略（选定）：必须仍属于委托基线覆盖的使用部分。
        if current_total <= 0:
            if covered_sources and not remaining:
                return False, CODE_USAGE_ABSENT, (
                    "%s 在当前材料中已不存在：签单时的覆盖来源 %s 已全部交还/退出，"
                    "其贡献被精确减扣后该词用例消失，退审。"
                    % (where, covered_sources)
                )
            return False, CODE_USAGE_ABSENT, (
                "%s 在当前材料中已不存在（全部来源都不再贡献），版本已复勘为缺项，退审。" % where
            )
        if not remaining:
            extra = sorted(s for s in current_sources if s not in covered_sources)
            hint = ("；当前仅有新来源 %s 支持，不在签单委托覆盖内，不能借新来源续权" % extra) if extra else ""
            return False, CODE_COVERED_SOURCES_GONE, (
                "%s 签单时由来源 %s 支持；这些覆盖来源现已全部交还/退出，"
                "该用例不再属于本委托覆盖的使用部分，退审%s。"
                % (where, covered_sources or "（无登记）", hint)
            )
        if len(covered_sources) > 1 and len(remaining) < len(covered_sources):
            gone = [s for s in covered_sources if s not in remaining]
            return True, "in_coverage_partial_source", (
                "%s 仍在委托覆盖内：覆盖来源 %s 已交还，但 %s 仍在贡献（计数随退出"
                "精确减扣，词用例存活），本次可受理。" % (where, gone, remaining)
            )
        return True, "in_coverage", (
            "%s 仍由全部登记覆盖来源 %s 支持，属于委托覆盖的使用部分，本次可受理。"
            % (where, remaining)
        )
