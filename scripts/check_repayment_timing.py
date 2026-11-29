"""Inspect historical repayment timing relative to proxy maturity."""

from pathlib import Path
from datetime import datetime, timezone

import duckdb


ROOT = Path(__file__).resolve().parent.parent
DATABASE = ROOT / "data/processed/sba.duckdb"
REPORT = ROOT / "reports/repayment_timing.txt"

QUERY = """
WITH classified_terms AS (
    SELECT
        *,
        CASE
            WHEN term_months > 0
                AND term_months <= 360
                AND term_months = floor(term_months)
            THEN CAST(term_months AS INTEGER)
        END AS usable_term_months
    FROM vw_risk_population
    WHERE revolver_indicator = 'N'
),
maturities AS (
    SELECT
        *,
        CAST(
            first_disbursement_date
            + usable_term_months * INTERVAL '1 month'
            AS DATE
        ) AS proxy_maturity_date
    FROM classified_terms
),
repayments AS (
    SELECT
        *,
        CASE
            WHEN proxy_maturity_date IS NULL
                THEN '04: Unusable reported term'
            WHEN paid_in_full_date
                < proxy_maturity_date - INTERVAL '30 days'
                THEN '01: More than 30 days before proxy maturity'
            WHEN paid_in_full_date
                <= proxy_maturity_date + INTERVAL '30 days'
                THEN '02: Within 30 days of proxy maturity'
            ELSE '03: More than 30 days after proxy maturity'
        END AS repayment_timing
    FROM maturities
    WHERE loan_status = 'PIF'
        AND paid_in_full_date
            <= first_disbursement_date + INTERVAL '36 months'
)
SELECT
    disbursement_fiscal_year,
    repayment_timing,
    count(*) AS repayment_records,
    sum(gross_approval) AS original_approval_dollars,
    count(*) FILTER (
        WHERE usable_term_months <= 36
    ) AS reported_term_up_to_36_months,
    count(*) FILTER (
        WHERE usable_term_months > 36
    ) AS reported_term_over_36_months,
    round(
        median(
            date_diff(
                'day',
                first_disbursement_date,
                paid_in_full_date
            )
        ),
        1
    ) AS median_days_to_repayment
FROM repayments
GROUP BY disbursement_fiscal_year, repayment_timing
ORDER BY disbursement_fiscal_year, repayment_timing
"""


def main():
    if not DATABASE.is_file():
        raise FileNotFoundError(DATABASE)

    with duckdb.connect(str(DATABASE), read_only=True) as con:
        result = con.execute(QUERY)
        columns = [item[0] for item in result.description]
        rows = result.fetchall()

        expected = dict(
            con.execute("""
                SELECT
                    disbursement_fiscal_year,
                    count(*)
                FROM vw_risk_population
                WHERE revolver_indicator = 'N'
                    AND loan_status = 'PIF'
                    AND paid_in_full_date
                        <= first_disbursement_date
                            + INTERVAL '36 months'
                GROUP BY disbursement_fiscal_year
            """).fetchall()
        )

        actual = {}
        for row in rows:
            fiscal_year = row[0]
            actual[fiscal_year] = actual.get(fiscal_year, 0) + row[2]

        if not rows:
            raise AssertionError("No historical repayments found.")

        if actual != expected:
            raise AssertionError(
                f"Repayment counts do not reconcile: "
                f"{actual} versus {expected}"
            )

        lines = [
            "SBA HISTORICAL REPAYMENT TIMING",
            datetime.now(timezone.utc).isoformat(),
            "",
            "PASS: Classified counts reconcile to all term-loan "
            "PIF records within 36 months.",
            "",
            "Proxy maturity = first disbursement + reported term.",
            "The 30-day band is an adjustable classification convention, "
            "not a contractual grace period.",
            "Reported terms may reflect modifications. Classification "
            "does not prove contractual prepayment.",
            "Original approval dollars are not repayment proceeds "
            "or outstanding balances.",
            "Unusable terms remain visible rather than being imputed.",
            "This report describes repayment events; it does not "
            "estimate a prepayment hazard.",
            "",
            " | ".join(columns),
        ]

        lines.extend(
            " | ".join(
                "NULL" if value is None else str(value)
                for value in row
            )
            for row in rows
        )

        lines.extend([
            "",
            f"Total repayments classified: {sum(actual.values()):,}",
            "Both processed CSVs unchanged.",
        ])

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"Saved one TXT report: {REPORT}")
    print("Both CSVs unchanged.")


if __name__ == "__main__":
    main()
