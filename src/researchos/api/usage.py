"""Public run counters. Absent data must never turn into available budget."""

from collections.abc import Mapping
from math import isfinite

from researchos.contracts import Request
from researchos.persistence.usage import MAX_SAFE_INTEGER, display_count

_COUNTS = (
    "model_calls",
    "shared_model_calls",
    "model_calls_without_usage",
    "shared_model_calls_without_usage",
    "local_tool_calls",
    "shared_local_tool_calls",
    "external_tool_calls",
    "unknown_operations",
    "pending_operations",
    "pending_model_calls",
    "input_tokens",
    "output_tokens",
    "token_budget_accounted",
)


def _amount(value: object) -> int | float | None:
    if type(value) is float and isfinite(value) and value >= 0:
        return value
    return display_count(value)


def public_usage(
    ledger: Mapping[str, object], exported: Mapping[str, object]
) -> dict[str, int | float | None]:
    # Use a single source for all counters. A partial older export can predate
    # a resume. It must not fill holes in a newer snapshot or override a debit.
    source = ledger or exported
    counts = {key: display_count(source.get(key)) for key in _COUNTS}
    calls = counts["model_calls"]
    pending = counts["pending_model_calls"]
    missing = counts["model_calls_without_usage"]
    if pending is not None and (
        (calls is not None and pending > calls)
        or (counts["pending_operations"] is not None and pending > counts["pending_operations"])
    ):
        counts["pending_model_calls"] = None
    if missing is not None and (
        (calls is not None and missing > calls) or (pending is not None and pending > missing)
    ):
        counts["model_calls_without_usage"] = None
    left, right = counts["input_tokens"], counts["output_tokens"]
    if (
        calls is None
        or missing
        or pending
        or ("model_calls_without_usage" in source and missing is None)
        or left is None
        or right is None
        or left + right > MAX_SAFE_INTEGER
        or (calls == 0 and left + right)
    ):
        counts["input_tokens"] = counts["output_tokens"] = None
    result: dict[str, int | float | None] = dict(counts)
    for key in ("active_seconds", "approval_wait_seconds", "cost"):
        result[key] = _amount(source.get(key))
    for key in ("rounds", "supplement_plans"):
        result[key] = display_count(source.get(key))
    # Only finished exports include plan/timing metadata. Reject stale metadata
    # when counts disagree with the live ledger.
    if (
        ledger
        and exported
        and all(
            display_count(exported.get(key)) == counts[key]
            for key in ("model_calls", "external_tool_calls", "local_tool_calls")
        )
    ):
        for key in ("rounds", "supplement_plans"):
            result[key] = display_count(exported.get(key))
        result["approval_wait_seconds"] = _amount(exported.get("approval_wait_seconds"))
        # The final event can advance the heartbeat just after export.
        elapsed = _amount(exported.get("active_seconds"))
        if elapsed is not None:
            result["active_seconds"] = elapsed
    return result


def remaining_budget(
    request: Request, usage: Mapping[str, int | float | None]
) -> dict[str, int | None]:
    def remaining(limit: int, shared_field: str, *fields: str) -> int | None:
        # Only A1 can share an F prefix. A missing count on that branch
        # cannot be read as a fresh, uncharged prefix.
        shared = display_count(usage.get(shared_field))
        if shared is None and request.strategy == "A1":
            return None
        used = shared or 0
        for field in fields:
            count = display_count(usage.get(field))
            if count is None:
                return None
            used += count
        return max(0, limit - used)

    return {
        "rounds": request.max_rounds,
        "tools": remaining(
            request.max_tools, "shared_local_tool_calls", "external_tool_calls", "local_tool_calls"
        ),
        "models": remaining(request.max_model_calls, "shared_model_calls", "model_calls"),
    }
