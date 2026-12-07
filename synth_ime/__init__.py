"""synth_ime - a shareable local input method with revocable personal learning.

The device learns "what follows the previous word" from synthetic corpus
sentences.  Each sentence carries the member who taught it and is sealed under
that member's secret token.  A member's contribution can be withdrawn to the
bit, and after withdrawal the device behaves exactly like one that never
contained that member's teaching.

Design: one merged owner-free count model plus device-sealed compensating
receipts; see DESIGN.md.

Business layer (task 2360, book-cart correction commissions):

* :mod:`synth_ime.organize` - verifiable correction commissions and version
  re-review against the real per-source coverage;
* :mod:`synth_ime.archive` - the library import desk: daily cataloger
  authority, archive catalog, hash-chained intake ledger, one-revision slot;
* :mod:`synth_ime.cart` - the command-line business entry point;
* :mod:`synth_ime.scenario` - the asserted end-to-end eight-act story.
"""

from .engine import (  # noqa: F401
    AuthError,
    Device,
    ImeError,
    JsonStore,
    MemoryStore,
    ReplayError,
    Store,
)
from .organize import (  # noqa: F401
    CommissionBook,
    CommissionError,
    CorrectionCommission,
    CorrectionItem,
    MaterialSnapshot,
    MaterialVersion,
    OrganizerOffice,
    POLICY_LIVE,
    POLICY_LOCKED,
    RereviewResult,
    RereviewItem,
    build_coverage,
)
from .archive import (  # noqa: F401
    ArchiveDesk,
    ArchiveCatalog,
    ArchiveError,
    AuditLog,
    IntakeRoster,
    IntakeOutcome,
    JsonDoc,
    RevisionSlots,
    KIND_ACCEPTED,
    KIND_CORRECTED,
    KIND_RETURNED,
)

__all__ = [
    "AuthError",
    "Device",
    "ImeError",
    "JsonStore",
    "MemoryStore",
    "ReplayError",
    "Store",
    # material organization (材料整理模块)
    "CommissionBook",
    "CommissionError",
    "CorrectionCommission",
    "CorrectionItem",
    "MaterialSnapshot",
    "MaterialVersion",
    "OrganizerOffice",
    "POLICY_LIVE",
    "POLICY_LOCKED",
    "RereviewResult",
    "RereviewItem",
    "build_coverage",
    # archive import endpoint (资料馆导入端)
    "ArchiveDesk",
    "ArchiveCatalog",
    "ArchiveError",
    "AuditLog",
    "IntakeRoster",
    "IntakeOutcome",
    "JsonDoc",
    "RevisionSlots",
    "KIND_ACCEPTED",
    "KIND_CORRECTED",
    "KIND_RETURNED",
]
