"""Executa a avaliação e mostra o placar: ``python3 -m evals [--json]``."""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict

from .suites import SUITES, run_suite


def main() -> int:
    parser = argparse.ArgumentParser(prog="python3 -m evals", description=__doc__)
    parser.add_argument("--json", action="store_true", help="resultado completo em JSON")
    arguments = parser.parse_args()
    with ProcessPoolExecutor(max_workers=3) as pool:
        results = dict(zip(SUITES, pool.map(run_suite, SUITES), strict=True))

    failures = [r for suite in results.values() for r in suite if not r.passed and not r.gap]
    # Lacuna que passou a ser detectada: a documentação ficou desatualizada.
    outdated = [r for suite in results.values() for r in suite if r.passed and r.gap]
    if arguments.json:
        print(json.dumps({name: [asdict(r) for r in suite] for name, suite in results.items()}, ensure_ascii=False, indent=1))
    else:
        print(f"{'suíte':<26}{'passou':>8}{'falhou':>8}{'lacunas':>9}")
        for name, suite in results.items():
            gaps = sum(r.gap for r in suite)
            passed = sum(r.passed and not r.gap for r in suite)
            print(f"{name:<26}{passed:>8}{len(suite) - gaps - passed:>8}{gaps:>9}")
        for title, found in (
            ("Falhas", failures), ("Lacunas que já não existem", outdated),
            ("Lacunas conhecidas (dependem da revisão humana)", [r for s in results.values() for r in s if r.gap and not r.passed]),
        ):
            if found:
                print(f"\n{title}:")
                print("\n".join(f"  - {r.name}{f' [{r.detail}]' if r.detail else ''}" for r in found))
    return 1 if failures or outdated else 0


if __name__ == "__main__":
    sys.exit(main())
