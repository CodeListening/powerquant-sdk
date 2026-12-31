"""Compare SDK wire contracts with a desktop checkout, without network access."""

import argparse
from pathlib import Path


def contracts(repo: Path) -> set[Path]:
    api = Path("docs/strategy-api")
    return {
        api / "openapi.yaml",
        api / "asyncapi.yaml",
        Path("fixtures/contract/strategy-api-cases.json"),
        *(p.relative_to(repo) for p in (repo / api / "schema").rglob("*.json")),
    }


def compare(sdk: Path, desktop: Path) -> list[Path]:
    mismatches = []
    for path in sorted(contracts(sdk) | contracts(desktop)):
        src, dst = sdk / path, desktop / path
        if not src.is_file() or not dst.is_file() or src.read_text("utf-8") != dst.read_text("utf-8"):
            mismatches.append(path)
    return mismatches


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    sdk = Path(__file__).resolve().parents[1]
    desktop = parser.parse_args().desktop.resolve()
    if sdk == desktop or not (desktop / "crates" / "server").is_dir():
        parser.error("expected a PowerQuant desktop checkout")
    differences = compare(sdk, desktop)
    if differences:
        for path in differences:
            print(f"missing or different: {path}")
        raise SystemExit(1)
    print(f"matched {len(contracts(sdk))} contract files")
