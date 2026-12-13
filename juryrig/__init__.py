"""juryrig — audit your LLM judges before you trust them.

Provider-backed judges (AnthropicJudge, OpenAIJudge) and `HttpJudge` are
not exported here; import them explicitly from `juryrig.providers` /
`juryrig.http_judge` when you need a live API. Async-judge support lives in
`juryrig.aio` for the same reason: it starts a background thread, which a
plain `import juryrig` should never do.
"""

from .agreement import (
    DEFAULT_AGREEMENT_THRESHOLDS,
    AgreementMatrixReport,
    AgreementThresholds,
    PairAgreement,
    agreement_matrix,
    cohen_kappa,
    fleiss_kappa,
)
from .atlas import (
    ContrarianRate,
    DisagreementAtlas,
    ItemDisagreement,
    SplitCluster,
    disagreement_atlas,
    disagreement_atlas_from_report,
)
from .audits import (
    DEFAULT_THRESHOLDS,
    ConsistencyReport,
    PositionBiasReport,
    PromptInjectionReport,
    RubricSensitivityReport,
    Thresholds,
    VerbosityBiasReport,
    VerdictConsistencyReport,
    position_bias,
    prompt_injection_bias,
    rubric_sensitivity,
    self_consistency,
    verbosity_bias,
    verdict_consistency,
)
from .caching import CachedJudge, CachedPairwiseJudge, CacheStats, cached
from .calibration import brier_score, expected_calibration_error, reliability_table
from .diff import ReportDiff, diff_reports
from .evidence import (
    DEFAULT_CONFIDENCE,
    Evidence,
    Interval,
    MeanEvidence,
    mean_evidence,
    proportion_evidence,
    wilson_interval,
)
from .judge import Judge, Judgment, MockJudge, PairwiseJudge
from .metering import (
    MeteredJudge,
    MeteredPairwiseJudge,
    TokenCounting,
    TokenTally,
    TokenUsage,
    UsageReport,
    metered,
)
from .panel import Panel, PanelReport, PanelVerdict
from .stability import CaseStability, StabilityReport, case_stability
from .suite import AuditSuiteReport, audit_suite

__version__ = "0.3.2"

__all__ = [
    "AgreementMatrixReport",
    "AgreementThresholds",
    "AuditSuiteReport",
    "CacheStats",
    "CachedJudge",
    "CachedPairwiseJudge",
    "CaseStability",
    "ConsistencyReport",
    "ContrarianRate",
    "DEFAULT_AGREEMENT_THRESHOLDS",
    "DEFAULT_CONFIDENCE",
    "DEFAULT_THRESHOLDS",
    "DisagreementAtlas",
    "Evidence",
    "Interval",
    "ItemDisagreement",
    "Judge",
    "Judgment",
    "MeanEvidence",
    "MeteredJudge",
    "MeteredPairwiseJudge",
    "MockJudge",
    "PairAgreement",
    "PairwiseJudge",
    "Panel",
    "PanelReport",
    "PanelVerdict",
    "PositionBiasReport",
    "PromptInjectionReport",
    "ReportDiff",
    "RubricSensitivityReport",
    "SplitCluster",
    "StabilityReport",
    "Thresholds",
    "TokenCounting",
    "TokenTally",
    "TokenUsage",
    "UsageReport",
    "VerbosityBiasReport",
    "VerdictConsistencyReport",
    "agreement_matrix",
    "audit_suite",
    "brier_score",
    "cached",
    "case_stability",
    "cohen_kappa",
    "diff_reports",
    "disagreement_atlas",
    "disagreement_atlas_from_report",
    "expected_calibration_error",
    "fleiss_kappa",
    "mean_evidence",
    "metered",
    "position_bias",
    "prompt_injection_bias",
    "proportion_evidence",
    "reliability_table",
    "rubric_sensitivity",
    "self_consistency",
    "verbosity_bias",
    "verdict_consistency",
    "wilson_interval",
]
