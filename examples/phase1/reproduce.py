"""Run and archive the three synthetic comparisons from section 08."""

import argparse
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from researchos.contracts import Request
from researchos.service import run_offline
from researchos.tools.local import LocalCorpus, default_corpus

QUESTION = "甲和乙哪个更好？请检查实验条件是否一致。"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    original = list(LocalCorpus.load(default_corpus()).documents)
    retest = next(doc for doc in original if doc.id == "D3")
    reversed_retest = retest.model_copy(
        update={"text": retest.text.replace("中的 13 个", "中的 15 个")}
    )
    variants = {
        "baseline": original,
        "missing-d3": [doc for doc in original if doc.id != retest.id],
        "reversed-d3": [reversed_retest if doc.id == retest.id else doc for doc in original],
    }
    args.output.mkdir(parents=True, exist_ok=True)
    for name, documents in variants.items():
        if (args.output / name).exists():
            parser.error(f"产物已存在，请使用新的输出目录 {args.output / name}")
        with TemporaryDirectory(prefix="researchos-phase1-") as temp:
            run = run_offline(Request(question=QUESTION), LocalCorpus(documents), Path(temp))
            copytree(run.directory, args.output / name)
        print(
            f"{name} {run.run_id} {run.report.status} {run.report.stop_reason}\n"
            f"  {run.report.summary_claims[0].text}"
        )


if __name__ == "__main__":
    main()
