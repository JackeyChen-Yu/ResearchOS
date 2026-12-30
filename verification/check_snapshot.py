"""Check bundled public counts and hashes. No network, model, or external files required."""

import json
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def check_snapshot() -> None:
    seen = set()
    for line in (HERE / "SHA256SUMS.txt").read_text("ascii").splitlines():
        digest, name = line.split("  ", 1)
        path = (HERE / name).resolve()
        require(path.is_relative_to(HERE) and name not in seen, "Invalid record name")
        seen.add(name)
        require(sha256(path.read_bytes()).hexdigest() == digest, "Checksum mismatch for " + name)
    require(
        {"experiments.json", "verification.json", "phase49/verification.json"} <= seen,
        "Missing acceptance records",
    )
    data = json.loads((HERE / "experiments.json").read_bytes())
    tests = json.loads((HERE / "verification.json").read_bytes())["test_suites"]["phase49_python"]
    require(
        sum(tests["suites"]) == tests["passed"] and tests["files"] == 202,
        "Python test counts disagree",
    )
    calls = tokens = 0
    require([r["phase"] for r in data["runs"]] == [38, 40, 42, 43, 44, 46, 48], "Missing run")
    for run in data["runs"]:
        usage = run["usage"]
        require(0 < usage["model_calls"] <= 8 and usage["external_tool_calls"] == 0, "Call count")
        require(len(run["limits"]) == usage["local_tool_calls"] <= 8, "Tool count")
        require(usage["rounds"] <= 2 and usage["active_seconds"] <= 120, "Run limits exceeded")
        calls += usage["model_calls"]
        tokens += usage["input_tokens"] + usage["output_tokens"]
        for block in [run["returned"], *run["writer"], run["published"], run["fallback"]]:
            points = block["points"]
            require(
                len(points) == 10 and set(points) <= {0, 1} and sum(points) == block["hits"],
                "Invalid coordinate count",
            )
            require(
                all(not hit or run["returned"]["points"][i] for i, hit in enumerate(points)),
                "Point absent from retrieved evidence",
            )
        if not run["stage_review_passed"]:
            require(run["published"]["unique_excerpts"] == 0, "Fallback counted as publication")
    require((calls, tokens) == (data["requests"], data["tokens"]), "Run totals disagree")
    earlier = data["earlier_record"]
    overall = data["phase18_through_49"]
    require(
        calls + earlier["requests"] == overall["requests"]
        and tokens + earlier["tokens"] == overall["tokens"],
        "Prior totals disagree",
    )
    print(f"OK: {len(seen)} checksums, 7 archived runs, {calls} requests, {tokens} tokens.")


if __name__ == "__main__":
    check_snapshot()
