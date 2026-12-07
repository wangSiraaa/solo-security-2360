"""更正委托与版本复勘的便捷入口（别名模块）。

材料整理模块的实现位于 :mod:`synth_ime.organize`；本模块按业务名词
"commission（更正委托）"重新导出其公开 API，方便 ``from synth_ime.commission
import CorrectionCommission, OrganizerOffice, RereviewResult`` 之类的用法。
资料馆导入端在 :mod:`synth_ime.archive`，业务 CLI 在 :mod:`synth_ime.cart`。
"""

from .organize import (  # noqa: F401
    BOOK_KIND,
    CLIENT_SIG_DOMAIN,
    COMMISSION_SIG_DOMAIN,
    RESULT_SIG_DOMAIN,
    POLICY_LIVE,
    POLICY_LOCKED,
    POLICIES,
    VERDICT_ELIGIBLE,
    CODE_USAGE_ABSENT,
    CODE_COVERED_SOURCES_GONE,
    CommissionBook,
    CommissionError,
    CorrectionCommission,
    CorrectionItem,
    MaterialSnapshot,
    MaterialVersion,
    OrganizerOffice,
    RereviewItem,
    RereviewResult,
    build_coverage,
    canon,
    client_signing_key,
    content_hash,
    device_fingerprint,
    entry_key,
    hmac_hex,
    now_iso,
    parse_dt,
    snapshot_from_coverage,
    verify_client_signoff,
    verify_hmac,
    verify_office_seal,
)

__all__ = [
    "BOOK_KIND", "CLIENT_SIG_DOMAIN", "COMMISSION_SIG_DOMAIN", "RESULT_SIG_DOMAIN",
    "POLICY_LIVE", "POLICY_LOCKED", "POLICIES", "VERDICT_ELIGIBLE",
    "CODE_USAGE_ABSENT", "CODE_COVERED_SOURCES_GONE",
    "CommissionBook", "CommissionError", "CorrectionCommission", "CorrectionItem",
    "MaterialSnapshot", "MaterialVersion", "OrganizerOffice", "RereviewItem",
    "RereviewResult", "build_coverage", "canon", "client_signing_key",
    "content_hash", "device_fingerprint", "entry_key", "hmac_hex", "now_iso",
    "parse_dt", "snapshot_from_coverage", "verify_client_signoff", "verify_hmac",
    "verify_office_seal",
]
