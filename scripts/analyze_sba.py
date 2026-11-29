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
        default=root / "sql" / "analyze_sba.sql",
    )

    parser.add_argument(
        "--report",
        type=Path,
        default=root / "reports" / "portfolio_baseline.txt",
    )

    args = parser.parse_args()

    if not args.database.is_file():
        parser.error(
            "Cleaned database not found. Run clean_sba.py first."
        )

    connection = duckdb.connect(str(args.database))

    report = [
        "SBA PORTFOLIO BASELINE",
        "Generated UTC: "
        + datetime.now(timezone.utc).isoformat(),
        (
            "Amounts are original approval dollars, "
            "not actual disbursements or outstanding balances."
        ),
        (
            "Rates are initial contractual rates, "
            "not current rates or interest spreads."
        ),
        (
            "Cohort outcomes are observed cumulative proportions "
            "among eligible records with sufficient potential "
            "follow-up. They are not lifetime PD estimates "
            "or evidence that rates caused losses."
        ),
        (
            "PIF means paid in full, not necessarily early "
            "prepayment. EXEMPT is not a performing label."
        ),
        (
            "Identical public records are retained. "
            "Counts represent records, not verified unique loans."
        ),
        (
            "Older vintages are shown separately rather than "
            "pooled into one historical default estimate."
        ),
        (
            "Cohort and segment views separate term and "
            "revolving products. Priced-record counts show "
            "initial-rate coverage."
        ),
        (
            "Sector groups combine manufacturing (31-33), "
            "retail (44-45), and transportation (48-49). "
            "Historical NAICS changes are not corrected."
        ),
    ]

    try:
        connection.execute("BEGIN")

        connection.execute(
            args.sql.read_text(encoding="utf-8")
        )

        approval_count = connection.execute(
            "SELECT COUNT(*) FROM vw_approval_activity"
        ).fetchone()[0]

        funded_count = connection.execute(
            "SELECT COUNT(*) FROM vw_recent_funded"
        ).fetchone()[0]

        quarterly_approvals = connection.execute(
            """
            SELECT SUM(approval_records)
            FROM vw_quarterly_approvals
            """
        ).fetchone()[0]

        quarterly_funded = connection.execute(
            """
            SELECT SUM(funded_records)
            FROM vw_quarterly_funded
            """
        ).fetchone()[0]

        segment_funded = connection.execute(
            """
            SELECT SUM(funded_records)
            FROM vw_recent_segment_mix
            """
        ).fetchone()[0]

        invalid_cohort_counts = connection.execute(
            """
            SELECT COUNT(*)
            FROM vw_cohort_outcomes
            WHERE
                chargeoffs_within_horizon
                + repayments_within_horizon
                > eligible_records
            """
        ).fetchone()[0]

        checks = {
            "Quarterly approval records reconcile":
                quarterly_approvals == approval_count,

            "Quarterly funded records reconcile":
                quarterly_funded == funded_count,

            "Segment funded records reconcile":
                segment_funded == funded_count,

            "Event counts fit cohort denominators":
                invalid_cohort_counts == 0,
        }

        for label, passed in checks.items():
            if not passed:
                raise AssertionError(
                    f"Validation failed: {label}"
                )

            report.append(f"PASS: {label}")

        queries = [
            (
                "RUN CONFIGURATION",
                "SELECT * FROM run_config",
            ),
            (
                (
                    "QUARTERLY APPROVALS "
                    "— cancellations and commitments included"
                ),
                """
                SELECT *
                FROM vw_quarterly_approvals
                ORDER BY approval_quarter
                """,
            ),
            (
                "QUARTERLY FUNDED LENDING",
                """
                SELECT *
                FROM vw_quarterly_funded
                ORDER BY disbursement_quarter
                """,
            ),
            (
                (
                    "LARGEST 25 SEGMENTS BY APPROVAL DOLLARS "
                    "— full results remain in SQL"
                ),
                """
                SELECT *
                FROM vw_recent_segment_mix
                ORDER BY
                    approval_dollars DESC,
                    industry_sector,
                    loan_size_tier,
                    business_stage,
                    revolver_indicator
                LIMIT 25
                """,
            ),
            (
                (
                    "COHORT OUTCOMES "
                    "— separate 12/24/36-month horizons; "
                    "do not add horizon counts"
                ),
                """
                SELECT *
                FROM vw_cohort_outcomes
                ORDER BY
                    horizon_months,
                    disbursement_quarter,
                    revolver_indicator
                """,
            ),
        ]

        for title, query in queries:
            result = connection.execute(query)

            report.append(title)

            report.append(
                " | ".join(
                    column[0]
                    for column in result.description
                )
            )

            report.extend(
                " | ".join(
                    "NULL" if value is None else str(value)
                    for value in row
                )
                for row in result.fetchall()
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
        "\n\n".join(report) + "\n",
        encoding="utf-8",
    )

    print("Created/updated five SQL views.")
    print(f"Saved one TXT report: {args.report.resolve()}")
    print("The existing sba_clean.csv was not changed.")


if __name__ == "__main__":
    main()
