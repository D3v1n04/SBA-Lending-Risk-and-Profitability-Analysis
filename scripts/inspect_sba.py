import argparse
import csv
import io
import json
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl
from openpyxl import load_workbook

DATES = ["AsOfDate", "ApprovalDate", "FirstDisbursementDate", "PaidInFullDate", "ChargeOffDate"]
NUMBERS = ["GrossApproval", "SBAGuaranteedApproval", "InitialInterestRate",
           "TermInMonths", "GrossChargeOffAmount", "JobsSupported"]
CATEGORIES = ["Program", "LoanStatus", "BusinessAge", "BusinessType",
              "FixedorVariableInterestInd", "RevolverStatus", "SoldSecMrktInd"]
REQUIRED = set(DATES + NUMBERS + CATEGORIES + ["LocationID", "BankName", "NaicsCode"])


def collect(query):
    return query.collect(engine="streaming")


def inspect_file(path, start, end, report):
    print(f"Inspecting {path.name}", flush=True)
    report.append("\nDATASET: " + path.name)

    def record(frame, filename):
        report.append(format_table(filename, frame.write_csv()))

    # Read all values as strings: ZIPs and identifiers retain leading zeros.
    # Parse strictly later and count every unsuccessful conversion.
    raw = pl.scan_csv(path, infer_schema=False, try_parse_dates=False)
    columns = raw.collect_schema().names()
    missing_columns = sorted(REQUIRED - set(columns))
    n = collect(raw.select(pl.len())).item()
    schema = pl.DataFrame({"column": columns, "source_read_type": ["String"] * len(columns)})
    record(schema, "schema.csv")
    stripped = raw.with_columns(pl.all().str.strip_chars().replace("", None))
    completeness = collect(stripped.select([
        pl.col(c).null_count().alias(c) for c in columns
    ])).unpivot(variable_name="column", value_name="missing_count").with_columns(
        (pl.col("missing_count") / n * 100 if n else pl.lit(None)).alias("missing_pct")
    )
    record(completeness, "missingness.csv")

    conversions = []
    for c in DATES:
        if c in columns:
            conversions.append(pl.col(c).str.strptime(pl.Date, "%Y-%m-%d", strict=False).alias(c + "__parsed"))
    for c in NUMBERS:
        if c in columns:
            conversions.append(pl.col(c).cast(pl.Float64, strict=False).alias(c + "__parsed"))
    typed = stripped.with_columns(conversions)
    parse_rows = []
    for c in DATES + NUMBERS:
        if c not in columns:
            continue
        result = collect(typed.select(
            (pl.col(c).is_not_null() & pl.col(c + "__parsed").is_null()).sum().alias("failures"),
            pl.col(c + "__parsed").min().alias("minimum"),
            pl.col(c + "__parsed").max().alias("maximum"),
        )).row(0, named=True)
        parse_rows.append({"column": c, **{k: str(v) if v is not None else None for k, v in result.items()}})
    record(pl.DataFrame(parse_rows), "parse_and_ranges.csv")

    for c in CATEGORIES:
        if c in columns:
            record(collect(stripped.group_by(c).agg(pl.len().alias("rows")).sort("rows", descending=True)), f"categories_{c}.csv")
    # Keep observed status labels above. Remove spaces only in a temporary comparison field.
    if "LoanStatus" in columns:
        typed = typed.with_columns(pl.col("LoanStatus").str.replace_all(r"\s+", "").str.to_uppercase().alias("__status"))
    checks = {}

    def rule(name, condition):
        checks[name] = condition.fill_null(False).sum().alias(name)

    if not missing_columns:
        d = lambda c: pl.col(c + "__parsed")
        rule("guarantee_above_gross_approval", d("SBAGuaranteedApproval") > d("GrossApproval"))
        rule("nonpositive_gross_approval", d("GrossApproval") <= 0)
        rule("negative_guaranteed_approval", d("SBAGuaranteedApproval") < 0)
        rule("negative_chargeoff_amount", d("GrossChargeOffAmount") < 0)
        rule("nonpositive_term", d("TermInMonths") <= 0)
        rule("negative_or_over_100_interest_rate", (d("InitialInterestRate") < 0) | (d("InitialInterestRate") > 100))
        rule("zero_initial_rate_review", d("InitialInterestRate") == 0)
        rule("disbursement_before_approval_review", d("FirstDisbursementDate") < d("ApprovalDate"))
        for c in ["ApprovalDate", "FirstDisbursementDate", "PaidInFullDate", "ChargeOffDate"]:
            rule(c + "_after_snapshot", d(c) > d("AsOfDate"))
        for c in ["PaidInFullDate", "ChargeOffDate"]:
            rule(c + "_before_disbursement", d(c) < d("FirstDisbursementDate"))
        rule("chargeoff_status_without_chargeoff_date", (pl.col("__status") == "CHGOFF") & d("ChargeOffDate").is_null())
        rule("paid_status_without_paid_date", (pl.col("__status") == "PIF") & d("PaidInFullDate").is_null())
        rule("both_paid_and_chargeoff_dates_review", d("PaidInFullDate").is_not_null() & d("ChargeOffDate").is_not_null())
        rule("chargeoff_status_without_positive_amount_review", (pl.col("__status") == "CHGOFF") & (d("GrossChargeOffAmount").is_null() | (d("GrossChargeOffAmount") <= 0)))
        record(collect(typed.select(list(checks.values()))).unpivot(variable_name="check", value_name="flagged_rows").with_columns(
            (pl.col("flagged_rows") / n * 100 if n else pl.lit(None)).alias("flagged_pct")
        ), "quality_flags.csv")

    # Count all approved records, including cancelled/undisbursed: no eligibility filter yet.
    window_counts = {}
    for c in ["ApprovalDate", "FirstDisbursementDate"]:
        if c not in columns:
            continue
        dated = typed.filter(pl.col(c + "__parsed").is_not_null())
        annual = collect(dated.group_by(pl.col(c + "__parsed").dt.year().alias("calendar_year")).agg(pl.len().alias("rows")).sort("calendar_year"))
        record(annual, f"years_{c}.csv")
        window = typed.filter(pl.col(c + "__parsed").is_between(start, end))
        window_counts[c] = collect(window.select(pl.len())).item()
        if "LoanStatus" in columns:
            record(collect(window.group_by("LoanStatus").agg(pl.len().alias("rows")).sort("rows", descending=True)), f"window_status_{c}.csv")
    # LocationID is NOT assumed to be a unique loan identifier.
    duplicates = collect(raw.select(pl.len().alias("rows"), pl.struct(pl.all()).n_unique().alias("distinct_exact_rows"))).row(0, named=True)
    summary = {"source_file": str(path.resolve()), "size_bytes": path.stat().st_size,
               "rows": n, "columns": len(columns), "missing_expected_columns": missing_columns,
               "exact_duplicate_excess_rows": duplicates["rows"] - duplicates["distinct_exact_rows"],
               "reporting_window_inclusive": [start.isoformat(), end.isoformat()],
               "window_rows_by_date_basis": window_counts,
               "notes": ["Raw files unchanged; no records dropped or imputed.",
                         "Missingness counts null, empty, and whitespace-only cells; other sentinels need review.",
                         "Flags require interpretation against the dictionary; they are not automatic exclusions.",
                         "Date-window counts include all statuses, not just eligible disbursed loans.",
                         "LocationID is not treated as a unique loan key."]}
    report.append("DATASET SUMMARY\n" + json.dumps(summary, indent=2))
    print(f"  {n:,} rows; {len(columns)} columns; window counts: {window_counts}", flush=True)
    return summary



def format_table(title, text):
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return title + "\n(empty)"
    widths = [max(len(row[i]) if i < len(row) else 0 for row in rows) for i in range(len(rows[0]))]
    lines = [title.removesuffix(".csv").replace("_", " ").upper()]
    for row in rows:
        lines.append(" | ".join(value.ljust(widths[i]) for i, value in enumerate(row)))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", required=True, type=Path, help="Inspect one downloaded snapshot folder")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent.parent / "reports" / "inspection")
    parser.add_argument("--start", type=date.fromisoformat, default=date(2023, 10, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 9, 30))
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("start must not be after end")
    files = sorted(args.raw_dir.glob("FOIA_7a_*.csv"))
    if not files:
        parser.error("No FOIA_7a_*.csv files found in --raw-dir")
    destination = args.output_dir / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination.mkdir(parents=True, exist_ok=False)
    report = ["SBA SOURCE DATA INSPECTION", "Polars version: " + pl.__version__, "Generated UTC: " + datetime.now(timezone.utc).isoformat(),
              "Read-only inspection. Flags require review; missing event dates can be legitimate."]
    for path in files:
        inspect_file(path, args.start, args.end, report)
    sheets = []
    dictionaries = sorted(args.raw_dir.glob("*data_dictionary*.xlsx"))
    for path in dictionaries:
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = [{"sheet": sheet.title, "rows": sheet.max_row, "columns": sheet.max_column} for sheet in book]
            report.append("DICTIONARY SHEETS\n" + json.dumps(sheets, indent=2))
        finally:
            book.close()
    (destination / "inspection_report.txt").write_text("\n\n".join(report) + "\n", encoding="utf-8")
    print(f"Reports saved to: {destination.resolve()}")


if __name__ == "__main__":
    main()
