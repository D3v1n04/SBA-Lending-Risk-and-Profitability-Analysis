import argparse
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl

DATES = ["AsOfDate", "ApprovalDate", "FirstDisbursementDate", "ChargeOffDate", "PaidInFullDate"]
NUMBERS = ["GrossApproval", "SBAGuaranteedApproval", "InitialInterestRate", "TermInMonths", "GrossChargeOffAmount"]
REQUIRED = DATES + NUMBERS + ["LoanStatus", "BusinessAge", "RevolverStatus", "SoldSecMrktInd", "FixedorVariableInterestInd"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2023, 10, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 9, 30))
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent.parent / "reports" / "diagnostics")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("start must not exceed end")
    files = sorted(args.raw_dir.glob("FOIA_7a_*.csv"))
    if not files:
        parser.error("No FOIA_7a_*.csv files found in --raw-dir")
    report = ["SBA DIAGNOSTICS BEFORE SQL CLEANING",
              "Generated UTC: " + datetime.now(timezone.utc).isoformat(),
              f"Reporting window (inclusive): {args.start} through {args.end}",
              "Main question: How should a hypothetical lender allocate a fixed new-lending budget to improve modeled three-year after-tax NPV?",
              "Supporting questions: origination mix; charge-off/repayment timing; segment risk; pricing versus risk; lender benchmarking; modeled profitability; constrained allocation scenarios.",
              "READ THIS FIRST: All records are preserved. Flags are diagnostic, not automatic exclusions. Counts overlap across flags and date scopes. EXEMPT is not a performing-loan label. LocationID is a lender ID. No unique loan identifier is assumed. Exact duplicate public rows may represent distinct loans.",
              "All source columns are initially read as strings. Blank cells are treated as missing in temporary expressions only. Unknown/Unanswered are reported separately. Report tables are complete unless explicitly labeled as samples."]

    def table(title, frame):
        with pl.Config(tbl_rows=-1, tbl_cols=-1, tbl_width_chars=220, fmt_str_lengths=85):
            report.extend([title, str(frame)])

    for path in files:
        print(f"Diagnosing {path.name}", flush=True)
        source = pl.read_csv(path, infer_schema=False, try_parse_dates=False)
        missing = sorted(set(REQUIRED) - set(source.columns))
        if missing:
            raise ValueError(f"Missing required columns in {path.name}: {missing}")
        report.append("DATASET: " + path.name)
        report.append("Source: " + str(path.resolve()))
        table("Exact duplicate source rows (not removed)", source.select(
            pl.len().alias("rows"), pl.struct(pl.all()).n_unique().alias("distinct_exact_rows")
        ).with_columns((pl.col("rows") - pl.col("distinct_exact_rows")).alias("duplicate_excess_rows")))
        frame = source.with_row_index("source_row_index").with_columns([
            pl.col(c).str.strip_chars().replace("", None) for c in source.columns
        ])
        parse_checks = []
        for c in DATES + NUMBERS:
            parsed = (pl.col(c).str.strptime(pl.Date, "%Y-%m-%d", strict=False) if c in DATES
                      else pl.col(c).cast(pl.Float64, strict=False))
            frame = frame.with_columns(parsed.alias(c + "_value"))
            parse_checks.append(frame.select(
                pl.lit(c).alias("field"),
                (pl.col(c).is_not_null() & pl.col(c + "_value").is_null()).sum().alias("parse_failures")))
        table("Conversion failures (not silently treated as valid missing data)", pl.concat(parse_checks))
        frame = frame.with_columns(pl.col("LoanStatus").str.replace_all(r"\s+", "").str.to_uppercase().alias("status"))
        v = lambda c: pl.col(c + "_value")
        frame = frame.with_columns(
            v("ApprovalDate").is_between(args.start, args.end).fill_null(False).alias("approved_in_window"),
            v("FirstDisbursementDate").is_between(args.start, args.end).fill_null(False).alias("disbursed_in_window"),
        )
        flags = {
            "missing_disbursement": v("FirstDisbursementDate").is_null(),
            "zero_rate": v("InitialInterestRate") == 0,
            "missing_rate": v("InitialInterestRate").is_null(),
            "invalid_term": v("TermInMonths").is_null() | (v("TermInMonths") <= 0),
            "disbursed_before_approval": v("FirstDisbursementDate") < v("ApprovalDate"),
            "disbursed_after_snapshot": v("FirstDisbursementDate") > v("AsOfDate"),
            "chargeoff_after_snapshot": v("ChargeOffDate") > v("AsOfDate"),
            "paid_before_disbursement": v("PaidInFullDate") < v("FirstDisbursementDate"),
            "chargeoff_before_disbursement": v("ChargeOffDate") < v("FirstDisbursementDate"),
            "chargeoff_without_date": (pl.col("status") == "CHGOFF") & v("ChargeOffDate").is_null(),
            "chargeoff_without_positive_amount": (pl.col("status") == "CHGOFF") & (v("GrossChargeOffAmount").is_null() | (v("GrossChargeOffAmount") <= 0)),
            "disbursement_over_3_years_after_approval": (v("FirstDisbursementDate") - v("ApprovalDate")).dt.total_days() > 1095,
        }
        frame = frame.with_columns([expr.fill_null(False).alias(name) for name, expr in flags.items()])
        for label, scope in [("All source rows", frame),
                             ("Approval-window rows (all statuses)", frame.filter("approved_in_window")),
                             ("Disbursement-window rows (all statuses)", frame.filter("disbursed_in_window"))]:
            report.append(label + f": {scope.height:,} rows")
            grouped = scope.group_by("status").agg(pl.len().alias("rows"), *[pl.col(c).sum().alias(c) for c in flags]).sort("status")
            # One compact section per flag avoids excessively wide tables.
            table(label + " — status counts", grouped.select("status", "rows"))
            for name in flags:
                table(label + " — " + name, grouped.select("status", "rows", pl.col(name).alias("flagged_rows")).with_columns(
                    (pl.col("flagged_rows") / pl.col("rows") * 100).alias("flagged_pct")))
            table(label + " — product and secondary-market mix", scope.group_by("RevolverStatus", "SoldSecMrktInd").agg(pl.len().alias("rows")).sort("rows", descending=True))
        annual = frame.with_columns(v("ApprovalDate").dt.year().alias("approval_calendar_year")).group_by("approval_calendar_year").agg(
            pl.len().alias("rows"),
            pl.col("missing_rate").sum(), pl.col("zero_rate").sum(),
            pl.col("BusinessAge").is_null().sum().alias("missing_business_age"),
            (pl.col("BusinessAge") == "Unanswered").fill_null(False).sum().alias("unanswered_business_age"),
            pl.col("SoldSecMrktInd").is_null().sum().alias("missing_sale_indicator"),
        ).sort("approval_calendar_year")
        table("Field coverage by approval calendar year — counts", annual)
        table("Business-age labels by approval calendar year — examine historical definition changes",
              frame.with_columns(v("ApprovalDate").dt.year().alias("approval_calendar_year")).group_by("approval_calendar_year", "BusinessAge").agg(pl.len().alias("rows")).sort("approval_calendar_year", "BusinessAge"))
        sample_cols = ["source_row_index", "status", "ApprovalDate", "FirstDisbursementDate", "AsOfDate", "ChargeOffDate", "PaidInFullDate", "GrossApproval", "InitialInterestRate", "TermInMonths", "approved_in_window", "disbursed_in_window"]
        for flag in ["disbursed_before_approval", "disbursed_after_snapshot", "chargeoff_after_snapshot", "paid_before_disbursement", "disbursement_over_3_years_after_approval"]:
            selected = frame.filter(pl.col(flag))
            table(f"Sample: {flag} — first 10 of {selected.height:,}; source_row_index is zero-based and is not a loan ID", selected.select(sample_cols).head(10))
        # Compare exact-source signatures, excluding temporary diagnostic columns.
        duplicate_rows = source.filter(pl.struct(pl.all()).is_duplicated())
        report.append(f"Rows belonging to exact duplicate groups: {duplicate_rows.height:,}. Investigate provenance; do not automatically deduplicate.")
        del source, frame
    report.append("NEXT DECISIONS: Define eligible origination and funded-loan populations separately; investigate date anomalies; preserve legitimate missing event dates; map borrower stages transparently; apply separate eligibility flags for credit timing and financial modeling in DuckDB SQL. Summary flags alone do not establish causes or prove duplicate loans.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    target = args.output_dir / f"sba_diagnostics_{stamp}.txt"
    with target.open("x", encoding="utf-8") as stream:
        stream.write("\n\n".join(report) + "\n")
    print(f"Saved one report: {target.resolve()}")


if __name__ == "__main__":
    main()
