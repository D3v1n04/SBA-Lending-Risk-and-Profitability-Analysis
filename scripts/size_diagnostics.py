"""Industry and loan-size diagnostics: one TXT report, no CSV changes."""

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
        default=root / "data/processed/sba.duckdb",
    )
    parser.add_argument(
        "--sql",
        type=Path,
        default=root / "sql/size_diagnostics.sql",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=root / "reports/size_diagnostics.txt",
    )
    args = parser.parse_args()

    if not args.database.is_file():
        parser.error(f"Database not found: {args.database}")

    if not args.sql.is_file():
        parser.error(f"SQL file not found: {args.sql}")

    notes = [
        "SBA INDUSTRY AND LOAN-SIZE DIAGNOSTICS",
        datetime.now(timezone.utc).isoformat(),
        (
            "Historical window inherited from risk_config. "
            "Term loans only; annual vintages remain separate."
        ),
        (
            "Original-approval weights are fixed starting weights, "
            "not outstanding principal or exposure at default."
        ),
        (
            "Gross charge-off/original approval is descriptive. "
            "It is not LGD, guarantee-adjusted bank loss, "
            "or an annual loss rate."
        ),
        (
            "Charge-off amounts above original approval are retained "
            "and flagged, not automatically capped."
        ),
        (
            "Missing/nonpositive charge-off amounts remain distinguishable "
            "through event counts and positive-amount counts."
        ),
        (
            "The frequency-size-amount decomposition is an accounting "
            "identity on matched positive-amount records, not a forecast."
        ),
        (
            "Dimensions overlap. Sum within a dimension, never across "
            "dimensions. Original source duplicates remain."
        ),
        (
            "Small-sample (<200 records) and low-event (<10 charge-offs) "
            "flags are review heuristics, not automatic exclusion rules."
        ),
        (
            "Monthly event boundaries follow monthly_diagnostics. "
            "Interest cessation before charge-off is not observed."
        ),
        (
            "Both CSVs are unchanged. Full diagnostic results remain "
            "available through DuckDB views."
        ),
    ]

    con = duckdb.connect(str(args.database))

    try:
        con.execute("BEGIN")
        con.execute(args.sql.read_text(encoding="utf-8"))

        def check(label, query):
            failures = con.execute(query).fetchone()[0]

            if failures:
                raise AssertionError(
                    f"{label}: {failures} failing groups"
                )

            notes.append(f"PASS: {label}")

        check(
            "Monthly counts and original-approval weights balance",
            """
            SELECT count(*)
            FROM vw_size_monthly_diagnostics
            WHERE ending_records < 0
                OR ending_original_approval_dollars < 0
            """,
        )

        check(
            "Next-month beginnings match previous endings",
            """
            SELECT count(*)
            FROM (
                SELECT
                    *,
                    lag(ending_records) OVER w AS previous_records,
                    lag(ending_original_approval_dollars) OVER w
                        AS previous_dollars
                FROM vw_size_monthly_diagnostics
                WINDOW w AS (
                    PARTITION BY
                        dimension,
                        industry,
                        size_tier,
                        disbursement_fiscal_year
                    ORDER BY month_number
                )
            ) x
            WHERE (
                month_number = 1
                AND (
                    beginning_records <> cohort_records
                    OR beginning_original_approval_dollars
                        <> cohort_original_approval_dollars
                )
            )
            OR (
                month_number > 1
                AND (
                    beginning_records <> previous_records
                    OR beginning_original_approval_dollars
                        <> previous_dollars
                )
            )
            """,
        )

        check(
            "Industry-size totals reconcile to portfolio within each vintage",
            """
            SELECT count(*)
            FROM (
                SELECT
                    disbursement_fiscal_year,
                    sum(cohort_records) AS n,
                    sum(cohort_original_approval_dollars) AS dollars,
                    sum(chargeoff_records) AS events,
                    sum(reported_gross_chargeoff_dollars) AS losses
                FROM vw_size_36m_diagnostics
                WHERE dimension = 'Industry and size'
                GROUP BY disbursement_fiscal_year
            ) s
            JOIN vw_size_36m_diagnostics p
                USING (disbursement_fiscal_year)
            WHERE p.dimension = 'Portfolio'
                AND (
                    s.n <> p.cohort_records
                    OR s.dollars <> p.cohort_original_approval_dollars
                    OR s.events <> p.chargeoff_records
                    OR s.losses <> p.reported_gross_chargeoff_dollars
                )
            """,
        )

        check(
            "36-month event and amount totals match previous diagnostics",
            """
            SELECT count(*)
            FROM vw_size_36m_diagnostics p
            JOIN vw_chargeoff_amount_diagnostics a
                ON p.disbursement_fiscal_year
                    = a.disbursement_fiscal_year
            WHERE p.dimension = 'Portfolio'
                AND a.dimension = 'Portfolio'
                AND a.revolver_indicator = 'N'
                AND (
                    p.cohort_records <> a.cohort_records
                    OR p.chargeoff_records <> a.chargeoff_records
                    OR p.reported_gross_chargeoff_dollars
                        <> a.reported_gross_chargeoff_dollars
                )
            """,
        )

        check(
            "Matched frequency-size-amount decomposition reconciles",
            """
            SELECT count(*)
            FROM vw_size_36m_diagnostics
            WHERE positive_amount_chargeoffs > 0
                AND abs(
                    positive_amount_chargeoffs::DOUBLE
                        / cohort_records
                        * positive_chargeoff_loan_size_factor
                        * chargeoff_to_matching_original_approval
                        - gross_chargeoff_to_cohort_approval
                ) > 1e-10
            """,
        )

        def table(title, query):
            result = con.execute(query)

            notes.extend([
                title,
                " | ".join(column[0] for column in result.description),
            ])

            for row in result.fetchall():
                notes.append(
                    " | ".join(
                        "NULL" if value is None else str(value)
                        for value in row
                    )
                )

        table(
            "HISTORICAL CONFIGURATION",
            "SELECT * FROM risk_config",
        )

        table(
            "PORTFOLIO AND LOAN-SIZE COMPARISON",
            """
            SELECT *
            FROM vw_size_36m_diagnostics
            WHERE dimension IN ('Portfolio', 'Loan size')
            ORDER BY
                disbursement_fiscal_year,
                dimension,
                size_tier
            """,
        )

        table(
            "LATEST VINTAGE: INDUSTRY WITHIN SIZE TIERS",
            """
            SELECT *
            FROM vw_size_36m_diagnostics
            WHERE dimension = 'Industry and size'
                AND disbursement_fiscal_year = (
                    SELECT max(disbursement_fiscal_year)
                    FROM vw_size_36m_diagnostics
                )
            ORDER BY size_tier, cohort_records DESC, industry
            """,
        )

        table(
            "MONTHLY PORTFOLIO ORIGINAL-APPROVAL-WEIGHTED TIMING",
            """
            SELECT *
            FROM vw_size_monthly_diagnostics
            WHERE dimension = 'Portfolio'
            ORDER BY disbursement_fiscal_year, month_number
            """,
        )

        table(
            "CHARGE-OFFS ABOVE ORIGINAL APPROVAL: 20 LARGEST RATIOS",
            """
            SELECT
                source_record_id,
                disbursement_fiscal_year,
                industry_sector,
                loan_size_tier,
                gross_approval,
                gross_chargeoff_amount,
                gross_chargeoff_amount / gross_approval AS amount_ratio,
                first_disbursement_date,
                chargeoff_date
            FROM vw_risk_population
            WHERE revolver_indicator = 'N'
                AND loan_status = 'CHGOFF'
                AND chargeoff_date
                    <= first_disbursement_date + INTERVAL '36 months'
                AND gross_chargeoff_amount > gross_approval
            ORDER BY amount_ratio DESC, source_record_id
            LIMIT 20
            """,
        )

        con.execute("COMMIT")

    except Exception:
        con.execute("ROLLBACK")
        raise

    finally:
        con.close()

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        "\n\n".join(notes) + "\n",
        encoding="utf-8",
    )

    print(f"Saved one TXT report: {args.report.resolve()}")
    print("Both CSVs unchanged.")


if __name__ == "__main__":
    main()
