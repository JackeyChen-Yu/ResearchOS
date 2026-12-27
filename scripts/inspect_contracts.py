"""Print one current contract or the compiled graph without loading settings or running a job."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from researchos import contracts
from researchos.evidence.ledger import Ledger
from researchos.graph.workflow import Workflow, compile_workflow
from researchos.providers.offline import RuleAdapter
from researchos.storage import Trace
from researchos.tools.local import LocalCorpus


def main() -> None:
    schemas = {
        name: cls
        for name, cls in vars(contracts).items()
        if isinstance(cls, type)
        and issubclass(cls, contracts.Contract)
        and cls != contracts.Contract
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=["graph", *sorted(schemas)])
    target = parser.parse_args().target
    if target == "graph":
        with TemporaryDirectory() as tmp:
            trace = Trace("inspect", Path(tmp) / "events.jsonl")
            workflow = Workflow(LocalCorpus([]), RuleAdapter(), Ledger(), trace)
            print(compile_workflow(workflow).get_graph(xray=True).draw_mermaid())
    else:
        print(json.dumps(schemas[target].model_json_schema(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
