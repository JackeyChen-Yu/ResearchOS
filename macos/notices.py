"""Carry distribution notices for the packaged runtime and frontend."""

import shutil
import sys
import sysconfig
from importlib.metadata import distributions
from pathlib import Path


def copy_notice(source: Path, target: Path) -> None:
    if source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def is_notice(name: str) -> bool:
    return name.lower().startswith(("license", "licence", "notice", "copying"))


def main() -> None:
    destination, builder, node_modules = map(Path, sys.argv[1:])
    runtime = Path(sysconfig.get_path("stdlib"))
    copy_notice(runtime / "LICENSE.txt", destination / "CPython" / "LICENSE.txt")
    for package in distributions(path=[sysconfig.get_path("purelib"), str(builder)]):
        for entry in package.files or ():
            if entry.parts[0].endswith(".dist-info") and (
                is_notice(entry.name) or "licenses" in entry.parts[1:-1]
            ):
                copy_notice(
                    Path(package.locate_file(entry)), destination / "Python" / Path(str(entry))
                )
    for file in node_modules.rglob("*"):
        if is_notice(file.name):
            copy_notice(file, destination / "JavaScript" / file.relative_to(node_modules))


if __name__ == "__main__":
    main()
