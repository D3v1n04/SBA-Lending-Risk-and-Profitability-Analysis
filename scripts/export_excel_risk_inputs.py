"""Export observed and smoothed monthly risk inputs. One CSV and one TXT."""

import argparse
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import duckdb


EXPORT_SQL = """
WITH joined AS (
    SELECT
        t.industry AS industry_sector,
        t.size_tier AS loan_size_tier,
        t.disbursement_fiscal_year,
        t.month_number,

        t.cohort_records,
        t.cohort_original_approval_dollars,
        t.beginning_records,
        t.monthly_chargeoff_records,
        t.monthly_repaid_records,
        t.ending_records,
        t.beginning_original_approval_dollars,

        s.cohort_records AS size_tier_cohort_records,
        s.beginning_records AS size_tier_beginning_records,

        t.monthly_chargeoff_records::DOUBLE
            / nullif(t.beginning_records, 0)
            AS observed_count_chargeoff_rate,

        t.monthly_repaid_records::DOUBLE
            / nullif(t.beginning_records, 0)
            AS observed_count_repayment_rate,

        s.monthly_chargeoff_records::DOUBLE
            / nullif(s.beginning_records, 0)
            AS size_tier_count_chargeoff_rate,

        s.monthly_repaid_records::DOUBLE
            / nullif(s.beginning_records, 0)
            AS size_tier_count_repayment_rate,

        t.original_approval_weighted_conditional_chargeoff_fraction
            AS observed_approval_weighted_chargeoff_rate,

        t.original_approval_weighted_conditional_repayment_fraction
            AS observed_approval_weighted_repayment_rate,

        s.original_approval_weighted_conditional_chargeoff_fraction
            AS size_tier_approval_weighted_chargeoff_rate,

        s.original_approval_weighted_conditional_repayment_fraction
            AS size_tier_approval_weighted_repayment_rate,

        t.beginning_records::DOUBLE
            / (t.beginning_records + $smoothing_records)
            AS segment_weight,

        a.chargeoff_records AS cohort_36m_chargeoff_records,
        a.repaid_records AS cohort_36m_repaid_records

    FROM vw_size_monthly_diagnostics t

    JOIN vw_size_monthly_diagnostics s
        ON s.dimension = 'Loan size'
        AND s.industry = 'All'
        AND s.size_tier = t.size_tier
        AND s.disbursement_fiscal_year
            = t.disbursement_fiscal_year
        AND s.month_number = t.month_number

    JOIN vw_size_36m_diagnostics a
        ON a.dimension = t.dimension
        AND a.industry = t.industry
        AND a.size_tier = t.size_tier
        AND a.disbursement_fiscal_year
            = t.disbursement_fiscal_year

    WHERE t.dimension = 'Industry and size'
)
SELECT
    'monthly_smoothed_v2' AS schema_version,

    concat(
        industry_sector, '|',
        loan_size_tier, '|',
        disbursement_fiscal_year, '|',
        month_number
    ) AS risk_lookup_key,

    *,

    $smoothing_records::DOUBLE AS smoothing_records,

    CASE WHEN size_tier_beginning_records > 0 THEN
        segment_weight * coalesce(observed_count_chargeoff_rate, 0)
        + (1 - segment_weight) * size_tier_count_chargeoff_rate
    END AS blended_count_chargeoff_rate,

    CASE WHEN size_tier_beginning_records > 0 THEN
        segment_weight * coalesce(observed_count_repayment_rate, 0)
        + (1 - segment_weight) * size_tier_count_repayment_rate
    END AS blended_count_repayment_rate,

    CASE WHEN size_tier_beginning_records > 0 THEN
        segment_weight
            * coalesce(observed_approval_weighted_chargeoff_rate, 0)
        + (1 - segment_weight)
            * size_tier_approval_weighted_chargeoff_rate
    END AS blended_approval_weighted_chargeoff_rate,

    CASE WHEN size_tier_beginning_records > 0 THEN
        segment_weight
            * coalesce(observed_approval_weighted_repayment_rate, 0)
        + (1 - segment_weight)
            * size_tier_approval_weighted_repayment_rate
    END AS blended_approval_weighted_repayment_rate,

    beginning_records = 0 AS segment_risk_set_exhausted,
    size_tier_beginning_records = 0 AS size_tier_risk_set_exhausted,

    cohort_records < 200 AS small_cohort_review,
    cohort_36m_chargeoff_records < 10 AS low_chargeoff_count_review

FROM joined

ORDER BY
    industry_sector,
    loan_size_tier,
    disbursement_fiscal_year,
    month_number
"""


def main():
    root = Path(__file__).resolve().parent.parent

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database",
        type=Path,
        default=root / "data/processed/sba.duckdb",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=root / "data/processed/sba_risk_assumptions.csv",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=root / "reports/excel_risk_inputs_validation.txt",
    )
    parser.add_argument(
        "--smoothing-records",
        type=float,
        default=200,
    )
    args = parser.parse_args()

    if not args.database.is_file():
        parser.error(f"Database not found: {args.database}")

    if (
        not math.isfinite(args.smoothing_records)
        or args.smoothing_records <= 0
    ):
        parser.error("--smoothing-records must be finite and positive.")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)

    temporary_output = args.output.with_suffix(".csv.part")
    con = duckdb.connect(str(args.database), read_only=True)

    checks = []

    try:
        con.execute(
            "CREATE TEMP TABLE excel_risk_export AS " + EXPORT_SQL,
            {"smoothing_records": args.smoothing_records},
        )

        def check(label, query):
            failures = con.execute(query).fetchone()[0]
            if failures:
                raise AssertionError(
                    f"{label}: {failures} failing rows or groups"
                )
            checks.append(f"PASS: {label}")

        rows = con.execute(
            "SELECT count(*) FROM excel_risk_export"
        ).fetchone()[0]

        if rows == 0:
            raise AssertionError("Export contains no rows.")

        check(
            "Lookup keys are unique",
            """
            SELECT count(*) - count(DISTINCT risk_lookup_key)
            FROM excel_risk_export
            """,
        )

        check(
            "Every target and vintage has all 36 months",
            """
            SELECT count(*)
            FROM (
                SELECT
                    industry_sector,
                    loan_size_tier,
                    disbursement_fiscal_year
                FROM excel_risk_export
                GROUP BY ALL
                HAVING count(*) <> 36
                    OR count(DISTINCT month_number) <> 36
                    OR min(month_number) <> 1
                    OR max(month_number) <> 36
            ) x
            """,
        )

        check(
            "All target groups were exported",
            """
            SELECT count(*)
            FROM vw_size_36m_diagnostics t
            WHERE t.dimension = 'Industry and size'
                AND NOT EXISTS (
                    SELECT 1
                    FROM excel_risk_export e
                    WHERE e.industry_sector = t.industry
                        AND e.loan_size_tier = t.size_tier
                        AND e.disbursement_fiscal_year
                            = t.disbursement_fiscal_year
                )
            """,
        )

        check(
            "Monthly record balances reconcile",
            """
            SELECT count(*)
            FROM excel_risk_export
            WHERE beginning_records
                - monthly_chargeoff_records
                - monthly_repaid_records <> ending_records
                OR ending_records < 0
            """,
        )

        check(
            "Weights are valid and preserve loan-size benchmarks",
            """
            SELECT count(*)
            FROM excel_risk_export
            WHERE segment_weight IS NULL
                OR segment_weight < 0
                OR segment_weight > 1
                OR beginning_records > size_tier_beginning_records
            """,
        )

        # Check observed, benchmark, and blended competing-event pairs.
        rate_pairs = [
            (
                "observed_count_chargeoff_rate",
                "observed_count_repayment_rate",
                "beginning_records",
            ),
            (
                "observed_approval_weighted_chargeoff_rate",
                "observed_approval_weighted_repayment_rate",
                "beginning_records",
            ),
            (
                "size_tier_count_chargeoff_rate",
                "size_tier_count_repayment_rate",
                "size_tier_beginning_records",
            ),
            (
                "size_tier_approval_weighted_chargeoff_rate",
                "size_tier_approval_weighted_repayment_rate",
                "size_tier_beginning_records",
            ),
            (
                "blended_count_chargeoff_rate",
                "blended_count_repayment_rate",
                "size_tier_beginning_records",
            ),
            (
                "blended_approval_weighted_chargeoff_rate",
                "blended_approval_weighted_repayment_rate",
                "size_tier_beginning_records",
            ),
        ]

        for chargeoff, repayment, denominator in rate_pairs:
            check(
                f"Valid competing rates: {chargeoff}",
                f"""
                SELECT count(*)
                FROM excel_risk_export
                WHERE (
                    {denominator} > 0
                    AND (
                        {chargeoff} IS NULL
                        OR {repayment} IS NULL
                        OR NOT isfinite({chargeoff})
                        OR NOT isfinite({repayment})
                        OR {chargeoff} < 0
                        OR {repayment} < 0
                        OR {chargeoff} + {repayment} > 1.0000000001
                    )
                )
                OR (
                    {denominator} = 0
                    AND (
                        {chargeoff} IS NOT NULL
                        OR {repayment} IS NOT NULL
                    )
                )
                """,
            )

        check(
            "Blended rates lie between segment and size-tier rates",
            """
            SELECT count(*)
            FROM excel_risk_export
            WHERE beginning_records > 0 AND (
                blended_count_chargeoff_rate <
                    least(
                        observed_count_chargeoff_rate,
                        size_tier_count_chargeoff_rate
                    ) - 1e-12
                OR blended_count_chargeoff_rate >
                    greatest(
                        observed_count_chargeoff_rate,
                        size_tier_count_chargeoff_rate
                    ) + 1e-12
                OR blended_count_repayment_rate <
                    least(
                        observed_count_repayment_rate,
                        size_tier_count_repayment_rate
                    ) - 1e-12
                OR blended_count_repayment_rate >
                    greatest(
                        observed_count_repayment_rate,
                        size_tier_count_repayment_rate
                    ) + 1e-12
                OR blended_approval_weighted_chargeoff_rate <
                    least(
                        observed_approval_weighted_chargeoff_rate,
                        size_tier_approval_weighted_chargeoff_rate
                    ) - 1e-12
                OR blended_approval_weighted_chargeoff_rate >
                    greatest(
                        observed_approval_weighted_chargeoff_rate,
                        size_tier_approval_weighted_chargeoff_rate
                    ) + 1e-12
                OR blended_approval_weighted_repayment_rate <
                    least(
                        observed_approval_weighted_repayment_rate,
                        size_tier_approval_weighted_repayment_rate
                    ) - 1e-12
                OR blended_approval_weighted_repayment_rate >
                    greatest(
                        observed_approval_weighted_repayment_rate,
                        size_tier_approval_weighted_repayment_rate
                    ) + 1e-12
            )
            """,
        )

        configuration = con.execute(
            "SELECT * FROM risk_config"
        ).fetchall()

        summary = con.execute(
            """
            SELECT
                disbursement_fiscal_year,
                count(*) AS segment_groups,
                count(*) FILTER (
                    WHERE cohort_36m_chargeoff_records = 0
                ) AS zero_chargeoff_groups_retained,
                count(*) FILTER (
                    WHERE low_chargeoff_count_review
                ) AS low_chargeoff_groups,
                round(min(segment_weight), 4) AS minimum_initial_weight,
                round(median(segment_weight), 4) AS median_initial_weight,
                round(max(segment_weight), 4) AS maximum_initial_weight
            FROM excel_risk_export
            WHERE month_number = 1
            GROUP BY disbursement_fiscal_year
            ORDER BY disbursement_fiscal_year
            """
        ).fetchall()

        columns = len(
            con.execute(
                "SELECT * FROM excel_risk_export LIMIT 0"
            ).description
        )

        report = [
            "SBA EXCEL RISK INPUTS VALIDATION — SMOOTHED V2",
            datetime.now(timezone.utc).isoformat(),
            f"Rows: {rows:,}; columns: {columns}",
            f"Historical configuration: {configuration}",
            f"Smoothing records: {args.smoothing_records}",
            *checks,
            "",
            "INITIAL SEGMENT WEIGHT SUMMARY",
            (
                "FY | Groups | Zero-chargeoff groups retained | "
                "Low-chargeoff groups | Min weight | "
                "Median weight | Max weight"
            ),
            *[" | ".join(map(str, row)) for row in summary],
            "",
            "INTERPRETATION",
            (
                "No segment is replaced because it has too few "
                "charge-offs. Zero-event observations are preserved."
            ),
            (
                "Monthly weight = segment beginning records / "
                "(segment beginning records + smoothing records)."
            ),
            (
                "Both competing events use the same weight. "
                "Count support also sets the weight for approval-weighted "
                "rates; this is a heuristic, not dollar effective sample size."
            ),
            (
                "Benchmark: same loan-size tier and same fiscal vintage. "
                "It includes the target industry and is not independent."
            ),
            (
                "Smoothing strength is an assumption, not a fitted "
                "parameter or a substitute for uncertainty analysis."
            ),
            (
                "Observed NULL rates mean no records remain at risk. "
                "A blended rate then uses the size-tier benchmark if available. "
                "If that benchmark is exhausted, blended rates remain NULL."
            ),
            (
                "Counts and original approvals repeat across months. "
                "Benchmark statistics also repeat across industries. "
                "Do not sum these repeated totals."
            ),
            (
                "Original-approval-weighted rates are not measured "
                "outstanding-balance hazards or calibrated default probabilities."
            ),
            (
                "Repayment includes ordinary maturity. These are not "
                "ready-to-use early-prepayment assumptions."
            ),
            (
                "Smoothing does not resolve loan-term differences, "
                "unobserved payment cessation, or future economic changes."
            ),
            (
                "Loss severity, guarantee recoveries, funding, taxes, "
                "and terminal values remain separate model assumptions."
            ),
            (
                "This replaces the earlier fallback CSV schema. "
                "sba_clean.csv and database views are unchanged."
            ),
            (
                "Rerun this export after upstream scripts that overwrite "
                "sba_risk_assumptions.csv."
            ),
        ]

        con.execute(
            """
            COPY excel_risk_export TO ?
            (FORMAT CSV, HEADER TRUE)
            """,
            [str(temporary_output.resolve())],
        )

        os.replace(temporary_output, args.output)

        args.report.write_text(
            "\n".join(report) + "\n",
            encoding="utf-8",
        )

    finally:
        con.close()
        if temporary_output.exists():
            temporary_output.unlink()

    print(f"Saved: {args.output.resolve()}")
    print(f"Rows: {rows:,}; columns: {columns}")
    print(f"Saved one TXT report: {args.report.resolve()}")
    print("sba_clean.csv unchanged.")


if __name__ == "__main__":
    main()
