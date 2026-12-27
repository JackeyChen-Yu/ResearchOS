"""Write a self-contained, private review page without executing embedded data."""

import json
import os
from pathlib import Path


def write_workspace(template: Path, slot: str, data: object, path: Path) -> None:
    if not path.name.endswith(".local.html"):
        raise ValueError("本地工作页须使用 .local.html 扩展名")
    html = template.read_text(encoding="utf-8")
    before, marker, after = html.partition(slot)
    if (
        not marker
        or slot in after
        or not before.rstrip().endswith('<script type="application/json" id="payload">')
        or not after.lstrip().startswith("</script>")
    ):
        raise ValueError("工作页模板缺少唯一的 JSON 数据插槽")
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).translate(
        str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(
        path,
        "x",
        encoding="utf-8",
        newline="\n",
        opener=lambda name, flags: os.open(name, flags, 0o600),
    ) as stream:
        stream.write(before + payload + after)
