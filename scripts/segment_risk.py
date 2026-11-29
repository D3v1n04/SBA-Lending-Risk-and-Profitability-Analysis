"""Segment risk and optional FRED ingestion.

Produces one TXT report.
Does not create or modify any CSV.
"""

import argparse
import json
import math
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import duckdb


def fetch_fred(root, connection):
    import requests
    from dotenv import load_dotenv

    load_dotenv(root / ".env")

    api_key = os.getenv("FRED_API_KEY")

    if not api_key:
        raise ValueError(
            "FRED_API_KEY is missing. "
            "Put it in your local .env file; "
            "do not paste it into chat."
        )

    start, end = connection.execute(
        """
        SELECT
            MIN(approval_date),
            MAX(snapshot_date)
        FROM sba_clean
        """
    ).fetchone()

    start -= timedelta(days=7)

    payload = {
        "downloaded_utc": datetime.now(timezone.utc).isoformat(),
        "responses": {},
    }

    rate_rows = []

    for series in ["DFF", "DPRIME", "DGS10"]:
        print(f"Downloading FRED series: {series}", flush=True)

        try:
            response = requests.get(
                "https://api.stlouisfed.org/fred/series/observations",
                params={
                    "series_id": series,
                    "api_key": api_key,
                    "file_type": "json",
                    "observation_start": start.isoformat(),
                    "observation_end": end.isoformat(),
                    "sort_order": "asc",
                    "limit": 100000,
                },
                timeout=90,
            )

        except requests.RequestException:
            # Avoid exposing a URL containing the API key.
            raise RuntimeError(
                f"FRED connection failed for {series}. "
                "Retry later."
            ) from None

        if response.status_code != 200:
            raise RuntimeError(
                f"FRED returned HTTP {response.status_code} "
                f"for {series}. Check your key and retry."
            )

        data = response.json()
        observations = data.get("observations", [])

        if (
            not observations
            or int(data["count"]) != len(observations)
        ):
            raise ValueError(
                f"Incomplete or empty FRED response for {series}."
            )

        payload["responses"][series] = data

        for observation in observations:
            observed_date = date.fromisoformat(
                observation["date"]
            )

            if not start <= observed_date <= end:
                raise ValueError(
                    "FRED returned an observation outside "
                    "the requested period."
                )

            # FRED uses "." for missing observations.
            # Preserve these in raw JSON, but do not turn them into zero.
            if observation["value"] == ".":
                continue

            value = float(observation["value"])

            if not math.isfinite(value):
                raise ValueError(
                    "FRED returned a nonfinite rate."
                )

            rate_rows.append(
                (series, observed_date, value)
            )

    raw_folder = root / "data" / "raw" / "fred"
    raw_folder.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )

    raw_path = raw_folder / f"fred_{timestamp}.json"

    # One combined raw snapshot containing all three responses.
    # The API key is not stored.
    raw_path.write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )

    connection.execute(
        """
        CREATE OR REPLACE TABLE fred_rates (
            series VARCHAR,
            observation_date DATE,
            rate_pct DOUBLE,

            PRIMARY KEY (
                series,
                observation_date
            )
        )
        """
    )

    connection.executemany(
        "INSERT INTO fred_rates VALUES (?, ?, ?)",
        rate_rows,
    )

    connection.execute(
        """
        CREATE OR REPLACE VIEW vw_initial_pricing_benchmarks AS

        SELECT
            a.source_record_id,
            a.approval_quarter,
            a.approval_date,
            a.gross_approval,
            a.usable_initial_rate_pct,
            a.rate_type,

            s.series,
            f.observation_date,
            f.rate_pct,

            a.usable_initial_rate_pct - f.rate_pct
                AS initial_rate_minus_benchmark_pp,

            DATE_DIFF(
                'day',
                f.observation_date,
                a.approval_date
            ) AS benchmark_lag_days

        FROM vw_sba_analysis a

        CROSS JOIN (
            VALUES ('DFF'), ('DPRIME'), ('DGS10')
        ) s(series)

        LEFT JOIN LATERAL (
            SELECT
                series,
                observation_date,
                rate_pct

            FROM fred_rates f

            WHERE f.series = s.series
                AND f.observation_date <= a.approval_date
                AND f.observation_date >=
                    a.approval_date - INTERVAL '7 days'

            ORDER BY observation_date DESC

            LIMIT 1

        ) f ON TRUE

        WHERE a.approved_in_window
            AND a.approval_reporting_eligible
            AND a.funded_analysis_eligible
        """
    )

    connection.execute(
        """
        CREATE OR REPLACE VIEW vw_pricing_benchmark_summary AS

        SELECT
            approval_quarter,
            series,

            COUNT(*) AS records,

            COUNT(rate_pct)
                AS matched_benchmark_records,

            COUNT(initial_rate_minus_benchmark_pp)
                AS priced_and_matched_records,

            ROUND(
                SUM(
                    gross_approval
                    * initial_rate_minus_benchmark_pp
                )
                /
                NULLIF(
                    SUM(gross_approval) FILTER (
                        WHERE initial_rate_minus_benchmark_pp
                            IS NOT NULL
                    ),
                    0
                ),
                3
            ) AS approval_weighted_rate_minus_benchmark_pp,

            MAX(benchmark_lag_days)
                AS maximum_lag_days

        FROM vw_initial_pricing_benchmarks

        GROUP BY
            approval_quarter,
            series
        """
    )

    return str(raw_path)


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
        default=root / "sql" / "segment_risk.sql",
    )

    parser.add_argument(
        "--report",
        type=Path,
        default=root / "reports" / "segment_risk.txt",
    )

    parser.add_argument(
        "--with-fred",
        action="store_true",
    )

    args = parser.parse_args()

    if not args.database.is_file():
        parser.error("Run the cleaning step first.")

    connection = duckdb.connect(str(args.database))

    notes = [
        "SBA SEGMENT RISK",
        "Generated UTC: "
        + datetime.now(timezone.utc).isoformat(),
        (
            "Historical disbursements from 2018-01-01. "
            "Vintage, product, dimension and horizon "
            "are kept separate."
        ),
        (
            "Counts represent source records; identical public "
            "records remain. Charge-off dates are not default "
            "dates. Repayment does not necessarily mean prepayment."
        ),
        (
            "Fewer than 200 records or 10 charge-offs triggers "
            "a review flag. These are heuristics, not formal "
            "reliability guarantees. Zero events is not zero risk."
        ),
        (
            "Wilson 95% intervals are illustrative binomial "
            "intervals. They do not account for borrower/lender "
            "clustering, duplicates, exclusions or regime shifts."
        ),
        (
            "The four dimension families repeat the same "
            "underlying records. Do not add dimension families "
            "or observation horizons together."
        ),
        (
            "Lender groups use SBA lender IDs. They are not "
            "reconciled parent-bank groups or rankings of "
            "underwriting quality."
        ),
        (
            "The report displays recent term-loan industry "
            "comparisons and the latest mature quarter at each "
            "horizon. Full results remain in SQL."
        ),
    ]

    try:
        connection.execute("BEGIN")

        connection.execute(
            args.sql.read_text(encoding="utf-8")
        )

        invalid_count = connection.execute(
            """
            SELECT COUNT(*)
            FROM vw_segment_risk

            WHERE chargeoffs + repayments > records
                OR wilson_lower_pct < 0
                OR wilson_upper_pct > 100
            """
        ).fetchone()[0]

        if invalid_count:
            raise AssertionError(
                "Invalid event counts or interval bounds."
            )

        for horizon in [12, 24, 36]:
            expected_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM vw_sba_analysis

                WHERE credit_timing_eligible
                    AND first_disbursement_date >=
                        DATE '2018-01-01'
                    AND first_disbursement_date
                        + ? * INTERVAL '1 month'
                        <= snapshot_date
                """,
                [horizon],
            ).fetchone()[0]

            actual_count = connection.execute(
                """
                SELECT SUM(records)
                FROM vw_segment_risk

                WHERE horizon_months = ?
                    AND dimension = 'Industry'
                """,
                [horizon],
            ).fetchone()[0]

            if actual_count != expected_count:
                raise AssertionError(
                    f"Denominator reconciliation failed "
                    f"for horizon {horizon}."
                )

        notes.append(
            "PASS: event counts, interval bounds, "
            "and horizon denominators reconcile."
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
            (
                "TERM-LOAN INDUSTRIES: 24-month outcomes; "
                "vintages since 2022"
            ),
            """
            SELECT *
            FROM vw_segment_risk

            WHERE dimension = 'Industry'
                AND revolver_indicator = 'N'
                AND horizon_months = 24
                AND disbursement_quarter >=
                    DATE '2022-01-01'

            ORDER BY
                disbursement_quarter,
                records DESC
            """,
        )

        table(
            (
                "LATEST MATURE QUARTER AT EACH HORIZON: "
                "15 largest groups per dimension"
            ),
            """
            SELECT *
            FROM vw_segment_risk r

            WHERE revolver_indicator = 'N'

                AND disbursement_quarter = (
                    SELECT MAX(disbursement_quarter)
                    FROM vw_segment_risk x

                    WHERE x.horizon_months =
                        r.horizon_months
                )

            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY dimension, horizon_months
                ORDER BY records DESC, segment
            ) <= 15

            ORDER BY
                horizon_months,
                dimension,
                records DESC,
                segment
            """,
        )

        if args.with_fred:
            raw_path = fetch_fred(root, connection)

            notes.extend(
                [
                    "FRED raw snapshot: " + raw_path,
                    (
                        "DFF is a funding benchmark, not actual "
                        "bank funding cost. DPRIME is a pricing "
                        "reference, not the observed contractual "
                        "base. DGS10 is context, not WACC."
                    ),
                    (
                        "Benchmarks use approval dates and the "
                        "latest nonmissing observation on or before "
                        "that date, at most seven days old."
                    ),
                    (
                        "Initial pricing dates can differ from "
                        "approval dates. These gaps are proxies, "
                        "not verified contractual spreads."
                    ),
                    (
                        "FRED observations are currently revised "
                        "historical data, not historical vintages "
                        "known to lenders at the time."
                    ),
                ]
            )

            table(
                "FRED OBSERVATION COVERAGE",
                """
                SELECT
                    series,
                    COUNT(*) AS observations,
                    MIN(observation_date) AS start_date,
                    MAX(observation_date) AS end_date

                FROM fred_rates

                GROUP BY series
                ORDER BY series
                """,
            )

            table(
                "APPROVAL-DATE INITIAL PRICING BENCHMARK PROXIES",
                """
                SELECT *
                FROM vw_pricing_benchmark_summary

                ORDER BY
                    approval_quarter,
                    series
                """,
            )

        else:
            notes.append(
                "FRED NOT RUN. Add FRED_API_KEY to your local "
                ".env and rerun with --with-fred."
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

    print(
        "No new CSV created; existing CSV unchanged."
    )


if __name__ == "__main__":
    main()
