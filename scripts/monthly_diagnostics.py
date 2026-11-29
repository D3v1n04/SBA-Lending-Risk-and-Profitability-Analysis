"""Validate monthly timing and charge-off amounts.

Creates one TXT report.
Does not modify either CSV.
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path

import duckdb


def main():
    root = Path(__file__).resolve().parent.parent

    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--database",
        type=Path,
        default=root / "data" / "processed" / "sba.duckdb",
    )

    parser.add_argument(
        "--sql",
        type=Path,
        default=root / "sql" / "monthly_diagnostics.sql",
    )

    parser.add_argument(
        "--report",
        type=Path,
        default=root / "reports" / "monthly_diagnostics.txt",
    )

    args = parser.parse_args()

    if not args.database.is_file():
        parser.error("Cleaned database not found.")

    connection = duckdb.connect(str(args.database))

    notes = [
        "SBA MONTHLY TIMING AND CHARGE-OFF AMOUNT DIAGNOSTICS",

        "Generated UTC: "
        + datetime.now(timezone.utc).isoformat(),

        (
            "Historical selection is inherited from "
            "risk_config and vw_risk_population."
        ),

        (
            "Monthly boundaries are disbursement anniversaries. "
            "Month 1 includes events on the disbursement date. "
            "Later periods are "
            "(previous anniversary, current anniversary]."
        ),

        (
            "Beginning records means not yet reported charged "
            "off or paid in full. It does not establish "
            "performing status."
        ),

        (
            "Charge-off dates can lag initial default. "
            "PIF includes maturity and other repayments; "
            "these are not verified early prepayments."
        ),

        (
            "Count-based conditional event fractions are not "
            "dollar-weighted loss rates. Applying them to "
            "balances requires an explicit approximation "
            "or a size-aware model."
        ),

        (
            "Gross charge-off divided by original approval "
            "is a descriptive ratio, NOT LGD. Exposure at "
            "default, recoveries and guarantee payouts "
            "are not observed here."
        ),

        (
            "Positive charge-off amounts are analyzed with "
            "their matching original approvals. Missing or "
            "nonpositive amounts are not replaced with zero."
        ),

        (
            "No guarantee-adjusted bank losses are calculated. "
            "Do not label charge-off amount multiplied by "
            "unguaranteed share as actual bank loss."
        ),

        (
            "Both CSVs remain unchanged. These views are "
            "diagnostics, not final cash-flow assumptions."
        ),

        (
            "Identical public records remain. Portfolio and "
            "industry summaries overlap; do not add them."
        ),

        (
            "Financial-input eligibility can differ from "
            "credit-timing eligibility."
        ),
    ]

    try:
        connection.execute("BEGIN")

        connection.execute(
            args.sql.read_text(encoding="utf-8")
        )

        def check(label, query):
            failing_groups = connection.execute(
                query
            ).fetchone()[0]

            if failing_groups:
                raise AssertionError(
                    f"{label}: "
                    f"{failing_groups} failing groups"
                )

            notes.append(f"PASS: {label}")

        check(
            "Monthly event counts are valid",
            """
            SELECT COUNT(*)
            FROM vw_monthly_event_counts

            WHERE ending_records < 0
                OR beginning_records > cohort_records
                OR monthly_chargeoffs + monthly_repayments
                    > beginning_records
            """,
        )

        check(
            "Ending records reconcile to next month beginnings",
            """
            SELECT COUNT(*)

            FROM (
                SELECT
                    *,

                    LAG(ending_records) OVER (
                        PARTITION BY
                            dimension,
                            segment,
                            disbursement_fiscal_year,
                            revolver_indicator

                        ORDER BY month_number
                    ) AS previous_ending

                FROM vw_monthly_event_counts
            ) x

            WHERE (
                month_number = 1
                AND beginning_records <> cohort_records
            )

            OR (
                month_number > 1
                AND beginning_records <> previous_ending
            )
            """,
        )

        check(
            "Monthly checkpoints match historical risk totals",
            """
            SELECT COUNT(*)

            FROM vw_monthly_event_counts m

            FULL OUTER JOIN vw_risk_assumptions r
                ON m.dimension = r.dimension
                AND m.segment = r.segment

                AND m.disbursement_fiscal_year =
                    r.disbursement_fiscal_year

                AND m.revolver_indicator =
                    r.revolver_indicator

                AND m.month_number = r.horizon_months

            WHERE (
                (
                    m.month_number IN (12, 24, 36)
                    AND m.dimension IN (
                        'Portfolio', 'Industry'
                    )
                )

                OR (
                    r.dimension IN (
                        'Portfolio', 'Industry'
                    )
                    AND m.month_number IS NULL
                )
            )

            AND (
                m.cohort_records
                    IS DISTINCT FROM r.sample_records

                OR m.cumulative_chargeoffs
                    IS DISTINCT FROM r.chargeoff_records

                OR m.cumulative_repayments
                    IS DISTINCT FROM r.repaid_records
            )
            """,
        )

        check(
            "36-month remaining records reconcile",
            """
            SELECT COUNT(*)
            FROM vw_monthly_event_counts

            WHERE month_number = 36

                AND ending_records
                    + cumulative_chargeoffs
                    + cumulative_repayments
                    <> cohort_records
            """,
        )

        check(
            "Amount counts reconcile with 36-month event totals",
            """
            SELECT COUNT(*)

            FROM vw_chargeoff_amount_diagnostics a

            JOIN vw_monthly_event_counts m
                USING (
                    dimension,
                    segment,
                    disbursement_fiscal_year,
                    revolver_indicator
                )

            WHERE m.month_number = 36

                AND (
                    a.chargeoff_records
                        <> m.cumulative_chargeoffs

                    OR a.usable_amount_records
                        > a.chargeoff_records
                )
            """,
        )

        def table(title, query):
            result = connection.execute(query)

            notes.append(title)

            notes.append(
                " | ".join(
                    column[0]
                    for column in result.description
                )
            )

            notes.extend(
                " | ".join(
                    "NULL" if value is None else str(value)
                    for value in row
                )
                for row in result.fetchall()
            )

        table(
            "HISTORICAL WINDOW",
            "SELECT * FROM risk_config",
        )

        table(
            "MONTHLY PORTFOLIO TIMING: term loans",
            """
            SELECT *
            FROM vw_monthly_event_counts

            WHERE dimension = 'Portfolio'
                AND revolver_indicator = 'N'

            ORDER BY
                disbursement_fiscal_year,
                month_number
            """,
        )

        table(
            "PORTFOLIO AMOUNT DIAGNOSTICS: products separate",
            """
            SELECT *
            FROM vw_chargeoff_amount_diagnostics

            WHERE dimension = 'Portfolio'

            ORDER BY
                disbursement_fiscal_year,
                revolver_indicator
            """,
        )

        table(
            "INDUSTRY AMOUNT DIAGNOSTICS: term loans",
            """
            SELECT *
            FROM vw_chargeoff_amount_diagnostics

            WHERE dimension = 'Industry'
                AND revolver_indicator = 'N'

            ORDER BY
                disbursement_fiscal_year,
                cohort_records DESC
            """,
        )

        connection.execute("COMMIT")

    except Exception:
        connection.execute("ROLLBACK")
        raise

    finally:
        connection.close()

    args.report.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    args.report.write_text(
        "\n\n".join(notes) + "\n",
        encoding="utf-8",
    )

    print(
        f"Saved one TXT report: {args.report.resolve()}"
    )

    print("Both CSVs unchanged.")


if __name__ == "__main__":
    main()
