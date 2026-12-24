"""Command line: python -m fire_impact cases/moss_landing_2025.json --out results"""
import argparse
from pathlib import Path

from .engine import HEADLINE, LABELS, run_case


def main():
    ap = argparse.ArgumentParser(description="Calculate the environmental impact of one fire event.")
    ap.add_argument("case", help="path to a case JSON file")
    ap.add_argument("--out", help="folder for the result workbook and CSV tables")
    ap.add_argument("--draws", type=int, help="number of Monte Carlo draws")
    args = ap.parse_args()

    result = run_case(args.case, n=args.draws)
    print(result.case.get("name", args.case))
    for key in HEADLINE:
        central, p5, p95 = result.range_of(key)
        print(f"  {LABELS.get(key, key):34s} {central:10,.1f}   ({p5:,.1f} to {p95:,.1f})")
    print("  balance residuals:", {k: f"{v:.1e}" for k, v in result.checks.items()})

    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        name = result.case.get("id", "case")
        (out / f"{name}_results.xlsx").write_bytes(result.to_excel())
        for table, df in result.tables().items():
            df.to_csv(out / f"{name}_{table}.csv", index=False)
        print(f"  tables written to {out}/")


if __name__ == "__main__":
    main()
