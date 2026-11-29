"""Add separately classified early-repayment rates to the existing risk CSV."""

from pathlib import Path
from datetime import datetime, timezone
import os

import duckdb


ROOT = Path(__file__).resolve().parent.parent
DATABASE = ROOT / "data/processed/sba.duckdb"
OUTPUT = ROOT / "data/processed/sba_risk_assumptions.csv"
REPORT = ROOT / "reports/early_repayment_validation.txt"

SQL = """
CREATE TEMP TABLE repayment_classification AS
WITH terms AS (
    SELECT
        *,
        CASE
            WHEN term_months > 0
                AND term_months <= 360
                AND term_months = floor(term_months)
            THEN CAST(term_months AS INTEGER)
        END AS usable_term
    FROM vw_size_diagnostic_records
    WHERE dimension IN ('Industry and size', 'Loan size')
),
classified AS (
    SELECT
        *,
        CAST(
            first_disbursement_date
            + usable_term * INTERVAL '1 month'
            AS DATE
        ) AS proxy_maturity_date
    FROM terms
)
SELECT
    *,
    CASE
        WHEN usable_term IS NULL THEN 'Unclassified term'
        WHEN paid_in_full_date
            < proxy_maturity_date - INTERVAL '30 days'
            THEN 'Early repayment proxy'
        WHEN paid_in_full_date
            <= proxy_maturity_date + INTERVAL '30 days'
            THEN 'Near proxy maturity'
        ELSE 'After proxy maturity'
    END AS repayment_class
FROM classified;


CREATE TEMP TABLE early_monthly AS
WITH periods AS (
    SELECT
        p.*,
        m.month_number,
        CAST(
            first_disbursement_date
            + (m.month_number - 1) * INTERVAL '1 month'
            AS DATE
        ) AS period_start,
        CAST(
            first_disbursement_date
            + m.month_number * INTERVAL '1 month'
            AS DATE
        ) AS period_end
    FROM repayment_classification p
    CROSS JOIN range(1, 37) m(month_number)
),
events AS (
    SELECT *
    FROM periods
    WHERE loan_status = 'PIF'
        AND paid_in_full_date <= period_end
        AND (
            paid_in_full_date > period_start
            OR (
                month_number = 1
                AND paid_in_full_date >= period_start
            )
        )
)
SELECT
    dimension,
    industry,
    size_tier,
    disbursement_fiscal_year,
    month_number,

    count(*) AS all_repayment_records,

    count(*) FILTER (
        WHERE repayment_class = 'Early repayment proxy'
    ) AS early_repayment_records,

    coalesce(
        sum(gross_approval) FILTER (
            WHERE repayment_class = 'Early repayment proxy'
        ),
        0
    ) AS early_repayment_original_approvals,

    count(*) FILTER (
        WHERE repayment_class = 'Near proxy maturity'
    ) AS near_maturity_records,

    count(*) FILTER (
        WHERE repayment_class = 'After proxy maturity'
    ) AS after_maturity_records,

    count(*) FILTER (
        WHERE repayment_class = 'Unclassified term'
    ) AS unclassified_term_records

FROM events
GROUP BY
    dimension,
    industry,
    size_tier,
    disbursement_fiscal_year,
    month_number;


CREATE TEMP TABLE export_fixed AS
WITH joined AS (
    SELECT
        e.* EXCLUDE (schema_version),
        coalesce(t.early_repayment_records, 0)
            AS monthly_early_repayment_records,

        coalesce(t.near_maturity_records, 0)
            AS monthly_near_maturity_records,

        coalesce(t.after_maturity_records, 0)
            AS monthly_after_maturity_records,

        coalesce(t.unclassified_term_records, 0)
            AS monthly_unclassified_term_repayments,

        coalesce(t.early_repayment_records, 0)::DOUBLE
            / nullif(tm.beginning_records, 0)
            AS observed_count_early_repayment_rate,

        coalesce(s.early_repayment_records, 0)::DOUBLE
            / nullif(sm.beginning_records, 0)
            AS size_tier_count_early_repayment_rate,

        coalesce(t.early_repayment_original_approvals, 0)
            / nullif(tm.beginning_original_approval_dollars, 0)
            AS observed_approval_weighted_early_repayment_rate,

        coalesce(s.early_repayment_original_approvals, 0)
            / nullif(sm.beginning_original_approval_dollars, 0)
            AS size_tier_approval_weighted_early_repayment_rate

    FROM export_original e

    JOIN vw_size_monthly_diagnostics tm
        ON tm.dimension = 'Industry and size'
        AND tm.industry = e.industry_sector
        AND tm.size_tier = e.loan_size_tier
        AND tm.disbursement_fiscal_year
            = e.disbursement_fiscal_year
        AND tm.month_number = e.month_number

    JOIN vw_size_monthly_diagnostics sm
        ON sm.dimension = 'Loan size'
        AND sm.industry = 'All'
        AND sm.size_tier = e.loan_size_tier
        AND sm.disbursement_fiscal_year
            = e.disbursement_fiscal_year
        AND sm.month_number = e.month_number

    LEFT JOIN early_monthly t
        ON t.dimension = tm.dimension
        AND t.industry = tm.industry
        AND t.size_tier = tm.size_tier
        AND t.disbursement_fiscal_year
            = tm.disbursement_fiscal_year
        AND t.month_number = tm.month_number

    LEFT JOIN early_monthly s
        ON s.dimension = sm.dimension
        AND s.industry = sm.industry
        AND s.size_tier = sm.size_tier
        AND s.disbursement_fiscal_year
            = sm.disbursement_fiscal_year
        AND s.month_number = sm.month_number
)
SELECT
    'monthly_smoothed_v3' AS schema_version,
    *,

    CASE WHEN size_tier_beginning_records > 0 THEN
        segment_weight
            * coalesce(observed_count_early_repayment_rate, 0)
        + (1 - segment_weight)
            * size_tier_count_early_repayment_rate
    END AS blended_count_early_repayment_rate,

    CASE WHEN size_tier_beginning_records > 0 THEN
        segment_weight
            * coalesce(
                observed_approval_weighted_early_repayment_rate,
                0
            )
        + (1 - segment_weight)
            * size_tier_approval_weighted_early_repayment_rate
    END AS blended_approval_weighted_early_repayment_rate

FROM joined
ORDER BY
    industry_sector,
    loan_size_tier,
    disbursement_fiscal_year,
    month_number;
"""


def main():
    if not DATABASE.is_file() or not OUTPUT.is_file():
        raise FileNotFoundError(
            "The existing DuckDB database and risk CSV are required."
        )

    temporary_output = OUTPUT.with_suffix(".csv.part")
    checks = []

    with duckdb.connect(str(DATABASE), read_only=True) as con:
        # Keep identifiers as text. Cast only fields used in calculations.
        con.execute(
            """
            CREATE TEMP TABLE original_text AS
            SELECT *
            FROM read_csv(?, header=true, all_varchar=true)
            """,
            [str(OUTPUT)],
        )

        versions = con.execute(
            "SELECT DISTINCT schema_version FROM original_text"
        ).fetchall()

        if versions != [("monthly_smoothed_v2",)]:
            raise RuntimeError(
                "This correction expects monthly_smoothed_v2. "
                f"Found: {versions}. No file was changed."
            )

        con.execute("""
            CREATE TEMP TABLE export_original AS
            SELECT * REPLACE (
                CAST(disbursement_fiscal_year AS INTEGER)
                    AS disbursement_fiscal_year,
                CAST(month_number AS INTEGER) AS month_number,
                CAST(segment_weight AS DOUBLE) AS segment_weight,
                CAST(size_tier_beginning_records AS BIGINT)
                    AS size_tier_beginning_records
            )
            FROM original_text
        """)

        con.execute(SQL)

        def check(label, query):
            failures = con.execute(query).fetchone()[0]
            if failures:
                raise AssertionError(
                    f"{label}: {failures} failures. CSV unchanged."
                )
            checks.append("PASS: " + label)

        check(
            "Row count unchanged",
            """
            SELECT abs(
                (SELECT count(*) FROM export_fixed)
                - (SELECT count(*) FROM export_original)
            )
            """,
        )

        check(
            "Lookup keys remain unique",
            """
            SELECT count(*) - count(DISTINCT risk_lookup_key)
            FROM export_fixed
            """,
        )

        check(
            "Repayment categories reconcile to original monthly counts",
            """
            SELECT count(*)
            FROM export_fixed
            WHERE monthly_early_repayment_records
                + monthly_near_maturity_records
                + monthly_after_maturity_records
                + monthly_unclassified_term_repayments
                <> CAST(monthly_repaid_records AS BIGINT)
            """,
        )

        for basis in ("count", "approval_weighted"):
            early = f"blended_{basis}_early_repayment_rate"
            total = f"blended_{basis}_repayment_rate"
            chargeoff = f"blended_{basis}_chargeoff_rate"

            check(
                f"Valid {basis} early-repayment rates",
                f"""
                SELECT count(*)
                FROM export_fixed
                WHERE (
                    size_tier_beginning_records > 0
                    AND (
                        {early} IS NULL
                        OR NOT isfinite({early})
                        OR {early} < 0
                        OR {early} > CAST({total} AS DOUBLE) + 1e-12
                        OR {early} + CAST({chargeoff} AS DOUBLE)
                            > 1.0000000001
                    )
                )
                OR (
                    size_tier_beginning_records = 0
                    AND {early} IS NOT NULL
                )
                """,
            )

        summary = con.execute("""
            SELECT
                disbursement_fiscal_year,
                sum(CAST(monthly_repaid_records AS BIGINT)),
                sum(monthly_early_repayment_records),
                sum(monthly_near_maturity_records),
                sum(monthly_after_maturity_records),
                sum(monthly_unclassified_term_repayments)
            FROM export_fixed
            GROUP BY disbursement_fiscal_year
            ORDER BY disbursement_fiscal_year
        """).fetchall()

        rows = con.execute(
            "SELECT count(*) FROM export_fixed"
        ).fetchone()[0]

        columns = len(
            con.execute("SELECT * FROM export_fixed LIMIT 0").description
        )

        lines = [
            "EARLY REPAYMENT INPUT CORRECTION",
            datetime.now(timezone.utc).isoformat(),
            f"Rows: {rows:,}; columns: {columns}",
            *checks,
            "",
            "FY | All repayments | Early proxy | Near maturity | "
            "After maturity | Unclassified term",
            *[" | ".join(map(str, row)) for row in summary],
            "",
            "Existing 35 fields and all-repayment curves are retained.",
            "Ten audit and early-repayment fields are appended.",
            "Early proxy: PIF more than 30 days before proxy maturity.",
            "Proxy maturity: first disbursement plus reported term.",
            "The 30-day convention is not a contractual grace period.",
            "Unusable terms are unclassified, not assumed early.",
            "Monthly denominators and smoothing weights are unchanged.",
            "These denominators follow observed public-status exits; "
            "they do not establish contractual performing populations.",
            "Reported terms may reflect modifications.",
            "These remain descriptive proxies, not calibrated forecasts.",
            "Projected contractual maturity must be handled separately.",
            "Do not count near/after-maturity repayments as additional "
            "early repayments.",
            "Updated risk CSV only; sba_clean.csv unchanged.",
            "Rerunning the older export script restores V2 and removes "
            "these additional fields.",
        ]

        try:
            con.execute(
                """
                COPY export_fixed TO ?
                (FORMAT CSV, HEADER TRUE)
                """,
                [str(temporary_output.resolve())],
            )
            os.replace(temporary_output, OUTPUT)
        finally:
            if temporary_output.exists():
                temporary_output.unlink()

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"Updated: {OUTPUT}")
    print(f"Rows: {rows:,}; columns: {columns}")
    print(f"Saved one TXT report: {REPORT}")
    print("sba_clean.csv unchanged.")


if __name__ == "__main__":
    main()
