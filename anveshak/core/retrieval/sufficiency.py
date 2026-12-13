"""Whether what was found answers the question: found, partial or not found."""

from typing import Literal

State = Literal["FOUND", "PARTIAL", "NOT_FOUND"]


def decide(probabilities: list[float | None], t_low: float, t_mid: float, min_good: int) -> State:
    """Without calibrated scores there is no FOUND: any card is PARTIAL."""
    scored = [p for p in probabilities if p is not None]
    if not probabilities or (scored and max(scored) < t_low):
        return "NOT_FOUND"
    return "FOUND" if sum(p >= t_mid for p in scored) >= min_good else "PARTIAL"
