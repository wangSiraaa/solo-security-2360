# synth_ime

A shareable local input method whose members' learning can be withdrawn exactly.

The tablet learns "after this word, what word follows" (and which words start a
sentence) from synthetic corpus sentences.  Several members may teach the same
word pair.  When a member leaves, their contribution is removed **to the count**,
so the tablet behaves exactly like one that never contained their teaching —
while words other members also taught still appear.  New sentence starts keep
completing from the remaining members and the public base.

All sentences in tests and examples are built from invented words.

## Architecture

One merged count model on the device, plus a device-sealed **compensating
receipt** per member holding the exact sentences they taught.  Leaving applies
the exact inverse of what they added, which is count-for-count the never-had
baseline.  Ordinary users cannot read the receipts (they are sealed); the
current user's disabled-word list is a post-filter that never changes the model.

See [DESIGN.md](DESIGN.md) for the argument, the rejected per-owner alternative,
and the security/replay analysis.

## Layout

```
synth_ime/
  seal.py      HMAC-SHA256 encrypt-then-MAC seal (stdlib only)
  engine.py    Device: learn / exit / restore / suggest / chain / local words
  corpus.py    synthetic-word corpora
  cli.py       command-line driver for the device
  organize.py  材料整理模块: correction commissions + version re-review
  archive.py   资料馆导入端: daily intake authority, catalog, hash-chained audit
  cart.py      图书车业务入口 CLI (commission/rereview/intake/status/...)
  scenario.py  end-to-end eight-act business scenario (asserted narrative)
tests/         unittest suite (no third-party deps)
scripts/
  inspect_shared_word.py  old shared-word count check for a git worktree
  run_scenario.py         run the commission→archive scenario
bookcart.py    root launcher for `python3 bookcart.py ...`
docs/          任务报告与取舍说明（中文）+ evidence/ 原始核对输出
```

## Quick start (Python API)

```python
from synth_ime.engine import Device, MemoryStore

A, B = "a"*64, "b"*64          # each member's private token
d = Device(MemoryStore())
d.set_base(["bra ka lo"])      # public base words
d.learn(A, ["bra ka mi", "bra zu po"])
d.learn(B, ["bra ka zu"])      # B also teaches bra -> ka

print(d.suggest("bra "))       # ['ka', 'zu']  (ka count 3, zu count 1)
d.exit(A)                      # A leaves
print(d.suggest("bra "))       # ['ka']  still there: B + base taught it
```

After `A` exits, `zu` (A-only) disappears and `ka` remains because both the base
corpus and `B` taught it.

## Quick start (CLI)

```bash
export PYTHONPATH=.
TOK_A=$(python3 -c "import secrets;print(secrets.token_hex(32))")
TOK_B=$(python3 -c "import secrets;print(secrets.token_hex(32))")
PY="python3 -m synth_ime.cli --db dev.json"

$PY init
$PY learn alice --token "$TOK_A" "bra ka lo"
$PY learn bob   --token "$TOK_B" "bra ka zu"
$PY suggest "bra "                 # ["ka"]
$PY exit alice --token "$TOK_A"    # revoke by token
$PY suggest "bra "                 # ["ka"]  (bob still taught it)
$PY exit --member-id uXXXXXXXXXXXX # or revoke by id, no token needed
$PY disable ka --as-user alice     # local filter only
$PY suggest "bra " --as-user alice # reroutes past disabled words
```

Use `--key-file dev.key` to keep the sealing key outside the state file.

## Running the tests

```bash
python3 -m unittest discover -s tests -v
```

The suite covers: exact baseline equivalence (randomised brute force),
shared-word survival, multi-member retention, reteach disappearance, order
independence, reboot non-resurrection, idempotent/repeated exit, backup replay
refusal, per-user local filtering, and seal tamper detection.

## 图书车修词委托 → 资料馆导入（任务 2360 业务层）

On top of the revocable device, `organize.py` + `archive.py` implement the
book-cart correction-commission workflow described in
[`docs/修词委托与资料馆导入.md`](docs/修词委托与资料馆导入.md):

* A signed **correction commission** lists exact `(context, target) -> corrected`
  word usages and records, at sign-off, the per-source support baseline and the
  material version fingerprint. It carries a client sign-off HMAC and an office
  seal HMAC that the archive can verify.
* **Version re-review** (`OrganizerOffice.rereview`) rebuilds real per-source
  coverage from the `Device` and decides per item whether the word still belongs
  to the commission-covered usage: `in_coverage` /
  `in_coverage_partial_source` (the two-source shared word survives one source
  exit — count 2→1) vs `usage_absent` / `covered_sources_gone` (a returned sole
  source, or only out-of-scope new sources). The result is signed and hash-bound
  to the commission.
* The **archive intake desk** consumes that real result together with the day's
  cataloger qualifications (`IntakeRoster`, individually revocable), enforces one
  revision per commission per shift, a shift cutoff, a version fence, and records
  every `accepted` / `returned` / `corrected` change in a hash-chained audit log.
  `ArchiveCatalog.is_effective` answers whether the in-archive correction is live;
  `who_can_process` lists the catalogers still qualified.
* The chosen policy is **live re-review at intake**; a pre-locked `locked-scope`
  policy is also implemented and demonstrated (act 8). The report weighs the
  two practical failure modes — missing the shift vs. exceeding correction
  rights.

Run the whole asserted story (8 acts, 59 checks) and inspect the evidence bundle:

```bash
python3 scripts/run_scenario.py cart-work          # exit 0 = all acts pass
python3 -m synth_ime.cart demo --workdir cart-work # same via the business CLI
python3 -m unittest tests.test_commission_flow -v  # 23 new tests
```

Step-by-step business entry points:

```bash
W=cart-cli-demo
python3 -m synth_ime.cart --workdir $W init
python3 -m synth_ime.cart --workdir $W seed-demo --next-day
python3 -m synth_ime.cart --workdir $W commission --commission-id CMM-1 \
  --day 2026-12-07 --valid-until 2026-12-08T18:00:00 \
  --item bra:ka=kaq --item bra:mi=miq
python3 -m synth_ime.cart --workdir $W rereview --commission CMM-1 --now 2026-12-07T10:00:00
python3 -m synth_ime.cart --workdir $W intake --commission CMM-1 --cataloger cat-li \
  --now 2026-12-07T10:05:00 --revision-id REV-01
python3 -m synth_ime.cart --workdir $W status --commission CMM-1
python3 -m synth_ime.cart --workdir $W processors --day 2026-12-07
python3 -m synth_ime.cart --workdir $W revoke-cataloger --cataloger cat-li --day 2026-12-07
python3 -m synth_ime.cart --workdir $W audit --commission CMM-1
```

The mandated independent-worktree check of the old shared-word example is
recorded in `docs/evidence/worktree-shared-word.txt` (worktree at
`/tmp/bookcart-wt`, same commit `f4a1cab`).
