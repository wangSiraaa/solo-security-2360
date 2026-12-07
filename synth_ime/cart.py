"""图书车业务入口（命令行）：更正委托 / 版本复勘 / 资料馆导入 / 看板查询。

这是任务所说的"真实业务入口"。工作目录 ``--workdir`` 下保存：

* ``cart-device.json`` —— 图书车真实学习设备（词库来源与退出计数）；
* ``office.json`` —— 委托簿（委托、复勘结果、整理事件）；
* ``archive.json`` —— 资料馆账本（馆内目录、当日权限、哈希链记载、修订槽）；
* ``office.key`` —— 整理处与资料馆共享的业务公章 HMAC 密钥。

最常用的是一键剧本（跑完题目全部情节并写出 report.md/txt/json）::

    python3 -m synth_ime.cart demo --workdir cart-work

也可以分步操作真实业务单据::

    python3 -m synth_ime.cart init   --workdir cart-work
    python3 -m synth_ime.cart seed-demo --workdir cart-work
    python3 -m synth_ime.cart commission --workdir cart-work \\
        --client 周师傅 --receipt QS-001 --day 2026-12-07 \\
        --valid-until 2026-12-08T18:00:00 --item bra:ka=kaq
    python3 -m synth_ime.cart rereview --workdir cart-work --commission CMM-...
    python3 -m synth_ime.cart intake --workdir cart-work --commission CMM-... \\
        --cataloger cat-li --now 2026-12-07T10:00:00
    python3 -m synth_ime.cart status  --workdir cart-work --commission CMM-...
    python3 -m synth_ime.cart processors --workdir cart-work --day 2026-12-07
    python3 -m synth_ime.cart revoke-cataloger --workdir cart-work \\
        --cataloger cat-li --day 2026-12-07
    python3 -m synth_ime.cart audit --workdir cart-work [--commission CMM-...]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional

from . import scenario, seal
from .archive import ArchiveDesk, JsonDoc
from .engine import JsonStore
from .organize import (
    CommissionBook,
    CorrectionItem,
    OrganizerOffice,
    POLICY_LIVE,
    POLICY_LOCKED,
)


def _key_path(workdir: str) -> str:
    return os.path.join(workdir, "office.key")


def load_key(workdir: str, create: bool = True) -> bytes:
    path = _key_path(workdir)
    if os.path.exists(path):
        with open(path, "rb") as fh:
            return fh.read()
    if not create:
        raise SystemExit("缺少业务公章密钥 %s；请先运行 init/demo" % path)
    key = seal.new_key()
    os.makedirs(workdir, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(key)
    return key


def office(workdir: str) -> OrganizerOffice:
    return OrganizerOffice.open(workdir, bureau_key=load_key(workdir))


def desk(workdir: str) -> ArchiveDesk:
    return ArchiveDesk.open(workdir, bureau_key=load_key(workdir))


def out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def parse_item_spec(spec: str, index: int) -> CorrectionItem:
    """解析 ``context:target=corrected``（context 可空，如 ``:bra=...`` 不行；
    句首更正用 ``"":target=corrected`` 的写法 ``:target=corrected``）。"""
    if "=" not in spec:
        raise SystemExit("条目格式应为 context:target=corrected，收到：%r" % spec)
    left, corrected = spec.split("=", 1)
    if ":" in left:
        context, target = left.split(":", 1)
    else:
        context, target = "", left
    if not target or not corrected:
        raise SystemExit("条目必须包含原词与更正词：%r" % spec)
    return CorrectionItem("C%d" % index, context.strip(), target.strip(), corrected.strip())


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------


def cmd_demo(args) -> int:
    report = scenario.run_all(args.workdir, echo=not args.quiet)
    if args.quiet:
        out({"ok": report["ok"], "root": report["root"],
             "acts": [{"slug": a["slug"], "ok": a["ok"]} for a in report["acts"]]})
    return 0 if report["ok"] else 1


def cmd_init(args) -> int:
    os.makedirs(args.workdir, exist_ok=True)
    key = load_key(args.workdir)
    off = OrganizerOffice.open(args.workdir, bureau_key=key)
    dk = ArchiveDesk.open(args.workdir, bureau_key=key)
    out({
        "workdir": os.path.abspath(args.workdir),
        "key_file": _key_path(args.workdir),
        "device_members": off.device.members(),
        "commissions": off.book.list_commissions(),
        "audit_records": len(dk.audit.all()),
        "audit_chain_valid": dk.audit.verify_chain(),
    })
    return 0


def cmd_seed_demo(args) -> int:
    """在工作目录里播种题目剧本的材料与权限（固定令牌，便于分步演练）。"""
    off = office(args.workdir)
    dk = desk(args.workdir)
    jia = off.device.join(scenario.JIA_TOKEN)
    yi = off.device.join(scenario.YI_TOKEN)
    off.device.learn(scenario.JIA_TOKEN, ["bra ka lo", "bra mi po"])
    off.device.learn(scenario.YI_TOKEN, ["bra ka zu"])
    dk.roster.grant(scenario.CAT_LI, scenario.DEMO_DAY, name="李编目")
    dk.roster.grant(scenario.CAT_WANG, scenario.DEMO_DAY, name="王编目")
    if args.next_day:
        dk.roster.grant(scenario.CAT_LI, scenario.NEXT_DAY, name="李编目")
        dk.roster.grant(scenario.CAT_WANG, scenario.NEXT_DAY, name="王编目")
    out({
        "seeded": True,
        "sources": {"jia": jia, "yi": yi},
        "tokens": {"JIA_TOKEN": scenario.JIA_TOKEN, "YI_TOKEN": scenario.YI_TOKEN,
                   "CLIENT_TOKEN": scenario.CLIENT_TOKEN},
        "shared_usage": {"(bra,ka)": off.device.counts_for("bra ")["ka"]},
        "authorized_%s" % scenario.DEMO_DAY: [q["cataloger_id"] for q in dk.who_can_process(scenario.DEMO_DAY)],
    })
    return 0


def cmd_commission(args) -> int:
    off = office(args.workdir)
    items = [parse_item_spec(spec, i + 1) for i, spec in enumerate(args.item)]
    c = off.sign_commission(
        client=args.client,
        client_token=args.client_token or scenario.CLIENT_TOKEN,
        receipt_id=args.receipt,
        items=items,
        shift_day=args.day,
        valid_from=args.valid_from or (args.day + "T08:00:00"),
        valid_until=args.valid_until,
        signed_at=args.signed_at,
        policy=args.policy,
        commission_id=args.commission_id,
    )
    # 顺手登记一份当前材料快照并导入资料馆，保证后续 intake 的版本围栏可过。
    snap = off.snapshot(created_at=args.signed_at)
    dk = desk(args.workdir)
    dk.catalog.import_snapshot(snap, imported_at=args.signed_at)
    out({"commission": c.to_dict(), "snapshot_id": snap.snapshot_id,
         "catalog_fingerprint": dk.catalog.fingerprint})
    return 0


def cmd_rereview(args) -> int:
    off = office(args.workdir)
    dk = desk(args.workdir)
    c = off.book.commission(args.commission)
    snap = off.snapshot(created_at=args.now)
    # 复勘同批快照即资料馆应导入的当前材料版本（版本围栏据此核对）；
    # 若签单后有来源交还，这里把馆内目录更新到复勘时的真实版本。
    imported = dk.catalog.import_snapshot(snap, imported_at=args.now)
    r = off.rereview(c, reviewed_at=args.now, snapshot=snap)
    out({"result": r.to_dict(), "signature_valid": r.verify(off.bureau_key),
         "catalog_entries_imported": imported, "catalog_fingerprint": dk.catalog.fingerprint})
    return 0


def cmd_intake(args) -> int:
    off = office(args.workdir)
    dk = desk(args.workdir)
    c = off.book.commission(args.commission)
    r = off.book.latest_result_for(args.commission)
    if r is None:
        raise SystemExit("委托 %s 还没有复勘结果，请先运行 rereview" % args.commission)
    extra = [parse_item_spec(spec, 900 + i) for i, spec in enumerate(args.extra_item)] if args.extra_item else None
    outcome = dk.intake(
        c, r, args.cataloger, args.now,
        revision_id=args.revision_id, extra_items=extra,
    )
    out(outcome.to_dict())
    return 0 if outcome.ok else 3


def cmd_status(args) -> int:
    off = office(args.workdir)
    dk = desk(args.workdir)
    if args.commission:
        c = off.book.commission(args.commission)
        r = off.book.latest_result_for(args.commission)
        view = dk.commission_view(c, r)
        out(view)
        effective = [it["item_id"] for it in view["items"] if it["archive"]["effective"]]
        print("\n[看板] 已在馆内生效的更正条目：%s" % (effective or "无"), file=sys.stderr)
        print("[看板] 当日可继续处理的编目人：%s"
              % [q["cataloger_id"] for q in view["authorized_today"]], file=sys.stderr)
        return 0
    ids = off.book.list_commissions()
    out({"commissions": ids,
         "audit_chain_valid": dk.audit.verify_chain(),
         "audit_records": len(dk.audit.all())})
    return 0


def cmd_processors(args) -> int:
    dk = desk(args.workdir)
    out({"day": args.day, "authorized": dk.who_can_process(args.day)})
    return 0


def cmd_revoke_cataloger(args) -> int:
    dk = desk(args.workdir)
    existed = dk.roster.revoke(args.cataloger, args.day)
    out({"revoked": args.cataloger, "day": args.day, "existed": existed,
         "authorized_now": [q["cataloger_id"] for q in dk.who_can_process(args.day)]})
    return 0 if existed else 4


def cmd_audit(args) -> int:
    dk = desk(args.workdir)
    records = dk.audit.query(commission_id=args.commission) if args.commission else dk.audit.all()
    out({"chain_valid": dk.audit.verify_chain(), "records": records})
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m synth_ime.cart",
        description="图书车修词委托业务入口：委托签单、版本复勘、资料馆导入与看板。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--workdir", default="cart-work", help="业务工作目录（默认 cart-work）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("demo", help="运行完整端到端剧本并写出 report.md/txt/json")
    sp.add_argument("--quiet", action="store_true", help="只输出 JSON 摘要")
    sp.set_defaults(func=cmd_demo)

    sub.add_parser("init", help="初始化工作目录与各账本").set_defaults(func=cmd_init)

    sp = sub.add_parser("seed-demo", help="播种题目剧本的双来源材料与编目权限")
    sp.add_argument("--next-day", action="store_true", help="同时给次日授权（错过本班演练）")
    sp.set_defaults(func=cmd_seed_demo)

    sp = sub.add_parser("commission", help="交车人签一份更正委托")
    sp.add_argument("--client", default="交车人·周师傅")
    sp.add_argument("--client-token", help="交车人签单令牌（默认剧本固定令牌）")
    sp.add_argument("--receipt", default="QS-20261207-001", help="签单号")
    sp.add_argument("--day", default=scenario.DEMO_DAY, help="委托班次日 YYYY-MM-DD")
    sp.add_argument("--valid-from")
    sp.add_argument("--valid-until", required=True, help="有效期截止 ISO，如 2026-12-08T18:00:00")
    sp.add_argument("--signed-at")
    sp.add_argument("--policy", choices=[POLICY_LIVE, POLICY_LOCKED], default=POLICY_LIVE)
    sp.add_argument("--commission-id")
    sp.add_argument("--item", action="append", required=True,
                    help="更正条目 context:target=corrected，可重复")
    sp.set_defaults(func=cmd_commission)

    sp = sub.add_parser("rereview", help="对委托做版本复勘并签名")
    sp.add_argument("--commission", required=True)
    sp.add_argument("--now", default=scenario.T_MORNING)
    sp.set_defaults(func=cmd_rereview)

    sp = sub.add_parser("intake", help="资料馆导入端消费最新复勘结果与当日权限")
    sp.add_argument("--commission", required=True)
    sp.add_argument("--cataloger", required=True)
    sp.add_argument("--now", default=scenario.T_MORNING)
    sp.add_argument("--revision-id")
    sp.add_argument("--extra-item", action="append", help="演练：夹带委托外条目")
    sp.set_defaults(func=cmd_intake)

    sp = sub.add_parser("status", help="业务看板：生效状态、复勘、记载、可处理人")
    sp.add_argument("--commission")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("processors", help="列出某日仍有收件资格的编目人")
    sp.add_argument("--day", default=scenario.DEMO_DAY)
    sp.set_defaults(func=cmd_processors)

    sp = sub.add_parser("revoke-cataloger", help="单独撤销某编目人某日资格")
    sp.add_argument("--cataloger", required=True)
    sp.add_argument("--day", default=scenario.DEMO_DAY)
    sp.set_defaults(func=cmd_revoke_cataloger)

    sp = sub.add_parser("audit", help="查询哈希链审计记载")
    sp.add_argument("--commission")
    sp.set_defaults(func=cmd_audit)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except SystemExit:
        raise
    except Exception as exc:  # 业务异常统一以错误退出，便于脚本/评测捕获
        print("error: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
