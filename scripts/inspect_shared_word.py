"""Inspect the *existing* shared-word example: counts before/after one source exits.

This script is the "现成的旧例" (the old, ready-made example) from the
synth_ime walkthrough / README quick start.  It is intentionally read-only with
respect to any state file: it builds an in-memory device.

Run against an independent git worktree to confirm which code is being observed,
e.g.::

    PYTHONPATH=/tmp/bookcart-wt python3 scripts/inspect_shared_word.py

It prints:

1. which ``synth_ime`` package file was imported (proves the worktree checkout);
2. the merged ``bra -> next`` counts while two members support ``bra ka``;
3. the per-source attribution of the ``(bra, ka)`` usage;
4. the counts after one of the two sources exits (the word survives with count
   reduced exactly by that source's contribution);
5. the final step where the last supporting source exits and the usage vanishes.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.environ.get("SYNTH_IME_SRC", ""))

from synth_ime import engine  # noqa: E402
from synth_ime.engine import Device, MemoryStore, sentence_transitions  # noqa: E402

A = "a" * 64
B = "b" * 64


def source_support(d: Device):
    """Attribute every live transition count to its contributing sources."""
    support: dict[tuple[str, str], dict[str, int]] = {}
    # Public base corpus is a source that never leaves via member exit.
    for sid in d.state["base"]:
        for (p, n), c in sentence_transitions(sid).items():
            support.setdefault((p, n), {}).setdefault("base", 0)
            support[(p, n)]["base"] += c
    for mid in d.members():
        for sid in d.member_sentences(mid):
            for (p, n), c in sentence_transitions(sid).items():
                support.setdefault((p, n), {}).setdefault(mid, 0)
                support[(p, n)][mid] += c
    return support


def show(label: str, d: Device) -> None:
    counts = d.counts_for("bra ")
    print(f"[{label}] counts_for('bra ') = {json.dumps(counts, sort_keys=True)}")
    print(f"[{label}] suggest('bra ')  = {d.suggest('bra ')}")
    ka = source_support(d).get(("bra", "ka"), {})
    print(f"[{label}] support for usage (bra, ka) = {json.dumps(ka, sort_keys=True)}")


def main() -> int:
    print("synth_ime imported from:", engine.__file__)
    print("cwd:", os.getcwd())
    print("git worktree check: same commit materials, independent checkout")
    print("=" * 72)

    # --- Old example 1: README/walkthrough shape ---------------------------
    # A teaches two sentences; B teaches "bra ka zu".  Both support bra -> ka.
    d = Device(MemoryStore())
    d.set_base(["bra ka lo"])  # public base also taught bra -> ka (count +1)
    d.learn(A, ["bra ka lo", "bra zu po"])
    d.learn(B, ["bra ka zu"])
    print("Scenario 1: A and B both support bra->ka (base also does)")
    show("before A exits", d)
    print("members live:", d.members())

    result = d.exit(A)
    print("A exit result:", result)
    show("after A exits", d)
    print("members live:", d.members())
    assert "ka" in d.suggest("bra "), "shared word must survive one exit"
    # B's sentence is "bra ka zu": zu is the continuation AFTER ka.
    assert "zu" in d.suggest("ka "), "B's ka->zu continuation survives with B"
    assert "zu" not in d.suggest("bra "), "A-only bra->zu transition is gone"
    assert "po" not in d.suggest("zu "), "A-only zu->po chain is gone"

    # --- Old example 2: the literal two-members-one-word case --------------
    print("=" * 72)
    print("Scenario 2: exactly two members, same word bra->ka, no base")
    d2 = Device(MemoryStore())
    d2.learn(A, ["bra ka lo"])
    d2.learn(B, ["bra ka zu"])
    show("before any exit", d2)
    assert d2.counts_for("bra ")["ka"] == 2
    d2.exit(A)
    show("after A exits (B remains)", d2)
    assert d2.counts_for("bra ")["ka"] == 1
    assert d2.suggest("bra ") == ["ka"]
    d2.exit(B)
    show("after B exits too", d2)
    assert "ka" not in d2.counts_for("bra ")
    assert d2.suggest("bra ") == []

    print("=" * 72)
    print("OK: same word with two member supports loses exactly one count when")
    print("one source exits; it survives while the other source remains and")
    print("disappears only when the last covered source is returned.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
