"""Trace one public regression from rankings to the archived writer input, with no model."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from typing import Any

from coverage_validation import MODES, validate
from view_probe import read_trial, require

SOURCE = Path(__file__).with_name("pdf-coverage.json")
CONTEXT = SOURCE.parents[1] / "phase10" / "context-probe.json"
TEMPLATE = SOURCE.with_name("coverage_view.html")
CONTEXT_SHA = "2ee7beec2d6f4604ceb13ddbf357f775c9f21eb004dae74bdb30787ee01eb8e1"
PAPERS = ("2210.03629", "2303.11366")
NAMES = ("observation", "thought", "memory", "reset")
SLOT = "__COVERAGE_DATA__"
type Row = dict[str, Any]
type Location = tuple[int, int, int, int]


def location(w: Row) -> Location:
    return w["paper"], w["page"], w["start"], w["end"]


def convert(w: list[Any]) -> Location:
    return PAPERS.index(w[0]) + 1, w[1], w[2], w[3]


def matches(window: Location, anchor: Location) -> bool:
    return window[:2] == anchor[:2] and window[2] <= anchor[2] < anchor[3] <= window[3]


def compare(raw: bytes, original: bytes) -> Row:
    data, context = read_trial(raw), read_trial(original)
    validate(data)
    # Pin the previously published writer selection. Recalculate its membership
    # from page ranges. Never infer writer input from appearance in a top five.
    canonical = json.dumps(context, sort_keys=True, separators=(",", ":")).encode()
    require(sha256(canonical).hexdigest() == CONTEXT_SHA)
    anchors = [location(a) for a in data["anchors"]]
    require(anchors == [convert(context["post_hoc_spans"][name]) for name in NAMES])
    for method in MODES:
        old = context["runs"][method]
        mode = data["runs"][method]
        seen: dict[str, set[Location]] = {
            "relevance": set(),
            "display": set(),
            "ranked_context": {convert(w) for w in old["ranked_context"]},
        }
        for row, ref in zip(mode["searches"], old["searches"], strict=True):
            require(ref["candidates"] == row["candidates"])
            require(ref["ranks_before_promotion"] == [w["rank"] for w in row["display"]["windows"]])
            for side in ("relevance", "display"):
                for w in row[side]["windows"]:
                    span = location(w)
                    seen[side].add(span)
                    w["writer"] = span in seen["ranked_context"]
                    w["anchors"] = [i for i, a in enumerate(anchors) if matches(span, a)]
        require(len(seen["display"]) == old["unique_windows"]["returned"])
        require(len(seen["ranked_context"]) == 8 and seen["ranked_context"] <= seen["display"])
        flow = {"candidate": [NAMES.index(name) for name in old["contained"]["candidate"]]}
        for stage, spans in seen.items():
            flow[stage] = [
                i for i, a in enumerate(anchors) if any(matches(span, a) for span in spans)
            ]
            if stage != "relevance":
                key = "returned" if stage == "display" else stage
                require([NAMES[i] for i in flow[stage]] == old["contained"][key])
        mode["flow"] = flow
        mode["candidate_unique"] = old["unique_windows"]["candidate"]
    return data


def render(data: Row) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    require(template.count(SLOT) == 1)
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    return template.replace(SLOT, encoded)


def export_csv(data: Row, path: Path) -> None:
    with path.open("x", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        fields = (
            "方式 查询序号 顺序 位置 论文 物理页 起点 终点不含 原名次 展示名次 锚点 同窗口入写作"
        )
        writer.writerow(fields.split())
        for method in MODES:
            for row in data["runs"][method]["searches"]:
                positions = {w["rank"]: i for i, w in enumerate(row["display"]["windows"], 1)}
                for arm in ("relevance", "display"):
                    for i, w in enumerate(row[arm]["windows"], 1):
                        writer.writerow(
                            [
                                method,
                                row["number"],
                                arm,
                                i,
                                ("ReAct", "Reflexion")[w["paper"] - 1],
                                w["page"],
                                w["start"],
                                w["end"],
                                w["rank"],
                                positions.get(w["rank"], ""),
                                " ".join(NAMES[j] for j in w["anchors"]),
                                int(w["writer"]),
                            ]
                        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--replay", type=Path, help="Optional matching record from another process")
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        paths = [p for p in (args.output, args.csv) if p]
        if len({p.resolve() for p in paths}) != len(paths) or any(
            p.exists() or p.is_symlink() or not p.parent.is_dir() for p in paths
        ):
            parser.error("请在已有目录下指定不同的新文件。")
        raw = args.source.read_bytes()
        original = CONTEXT.read_bytes()
        data = compare(raw, original)
        if args.replay:
            require(not args.source.samefile(args.replay))
            require(data == compare(args.replay.read_bytes(), original))
        if args.output:
            page = render(data)
            with args.output.open("x", encoding="utf-8", newline="\n") as out:
                out.write(page)
        if args.csv:
            export_csv(data, args.csv)
        print(json.dumps({m: data["runs"][m]["summary"] for m in MODES}))
    except (OSError, KeyError, ValueError, TypeError, OverflowError, RecursionError):
        parser.error("双论文排名、复跑记录或旧版写作选段未通过核对。")


if __name__ == "__main__":
    main()
