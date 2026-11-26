"""WAEC candidate readiness calculation."""

from decimal import Decimal

from demo.models import SchoolConfig, WaecCandidate


def compute_readiness(
    *,
    exam_fee_status,
    documents_complete,
    mock_avg,
    lab_practical_complete,
    pass_threshold=None,
):
    if pass_threshold is None:
        config = SchoolConfig.objects.only("pass_threshold").first()
        pass_threshold = Decimal("70") if config is None else config.pass_threshold
    fee_ok = exam_fee_status == WaecCandidate.FeeStatus.PAID
    mock_ok = mock_avg is not None and Decimal(str(mock_avg)) >= pass_threshold
    if fee_ok and documents_complete and mock_ok and lab_practical_complete:
        return WaecCandidate.Readiness.READY
    if exam_fee_status in {
        WaecCandidate.FeeStatus.UNPAID,
        WaecCandidate.FeeStatus.PARTIAL,
    }:
        return WaecCandidate.Readiness.FEE_PENDING
    return WaecCandidate.Readiness.AT_RISK


def apply_readiness(candidate, *, pass_threshold=None):
    candidate.readiness_status = compute_readiness(
        exam_fee_status=candidate.exam_fee_status,
        documents_complete=candidate.documents_complete,
        mock_avg=candidate.mock_avg,
        lab_practical_complete=candidate.lab_practical_complete,
        pass_threshold=pass_threshold,
    )
    return candidate
