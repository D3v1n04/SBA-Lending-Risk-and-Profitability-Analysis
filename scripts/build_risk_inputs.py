import argparse
import json
import math
import os
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import duckdb


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def download_fred(root, connection, start, end):
    import requests
    from dotenv import load_dotenv

    load_dotenv(root / ".env")

    api_key = os.getenv("FRED_API_KEY")

    if not api_key:
        raise ValueError(
            "Missing FRED_API_KEY in your local .env file."
        )

    # Allow prior observations for weekends and holidays.
    start -= timedelta(days=7)

    payload = {
        "downloaded_utc": datetime.now(timezone.utc).isoformat(),
        "responses": {},
    }

    rows = []

    for series in ["DFF", "DPRIME", "DGS10"]:
        print(f"Downloading FRED: {series}", flush=True)

        try:
            response = requests.get(
                "https://api.stlouisfed.org/fred/series/observations",
                params={
                    "series_id": series,
                    "api_key": api_key,
                    "file_type": "json",
                    "observation_start": start.isoformat(),
                    "observation_end": end.isoformat(),
                    "limit": 100000,
                    "sort_order": "asc",
                },
                timeout=90,
            )

        except requests.RequestException:
            # Do not expose request URLs containing the API key.
            raise RuntimeError(
                "FRED connection failed; retry later."
            ) from None

        if response.status_code != 200:
            raise RuntimeError(
                f"FRED HTTP {response.status_code} for {series}. "
                "Check your key and retry."
            )

        data = response.json()
        observations = data.get("observations", [])

        if (
            not observations
            or len(observations) != int(data["count"])
        ):
            raise ValueError(
                f"Empty or incomplete FRED response: {series}"
            )

        payload["responses"][series] = data
        usable_count = 0

        for item in observations:
            observed_date = date.fromisoformat(item["date"])

            if not start <= observed_date <= end:
                raise ValueError(
                    "FRED date outside requested range."
                )

            # "." means missing, not zero.
            if item["value"] == ".":
                continue

            value = float(item["value"])

            if not math.isfinite(value):
                raise ValueError("Nonfinite FRED rate.")

            rows.append(
                (series, observed_date, value)
            )

            usable_count += 1

        if not usable_count:
            raise ValueError(
                f"No usable observations: {series}"
            )

    folder = root / "data" / "raw" / "fred"
    folder.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )

    raw_path = folder / f"fred_{timestamp}.json"

    # One combined raw snapshot; the API key is not stored.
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
        rows,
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

            COUNT(rate_pct) AS matched_records,

            COUNT(initial_rate_minus_benchmark_pp)
                AS priced_matched_records,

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
            ) AS weighted_initial_rate_minus_benchmark_pp

        FROM vw_initial_pricing_benchmarks

        GROUP BY
            approval_quarter,
            series
        """
    )

    joined_count = connection.execute(
        """
        SELECT COUNT(*)
        FROM vw_initial_pricing_benchmarks
        """
    ).fetchone()[0]

    expected_count = connection.execute(
        """
        SELECT COUNT(*) * 3
        FROM vw_sba_analysis

        WHERE approved_in_window
            AND approval_reporting_eligible
            AND funded_analysis_eligible
        """
    ).fetchone()[0]

    if joined_count != expected_count:
        raise AssertionError(
            "Benchmark join changed the record count."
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
        default=root / "sql" / "build_risk_inputs.sql",
    )

    parser.add_argument(
        "--risk-start",
        type=date.fromisoformat,
        default=date(2020, 10, 1),
    )

    parser.add_argument(
        "--risk-end",
        type=date.fromisoformat,
        default=date(2023, 9, 30),
    )

    parser.add_argument(
        "--with-fred",
        action="store_true",
    )

    parser.add_argument(
        "--fred-only",
        action="store_true",
        help="Download benchmarks without rebuilding risk inputs.",
    )

    args = parser.parse_args()

    if not args.database.is_file():
        parser.error("Cleaned database missing.")

    if args.risk_start > args.risk_end:
        parser.error(
            "Historical start must not exceed end."
        )

    connection = duckdb.connect(str(args.database))

    output_path = (
        root / "data" / "processed" / "sba_risk_assumptions.csv"
    )

    report_path = (
        root / "reports" / "risk_inputs_validation.txt"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    notes = [
        "SBA RISK INPUT VALIDATION",
        "Generated UTC: "
        + datetime.now(timezone.utc).isoformat(),
        (
            f"Historical disbursements: {args.risk_start} "
            f"through {args.risk_end}."
        ),
        (
            "Recent reporting window is unchanged. "
            "sba_clean.csv is not modified."
        ),
        (
            "Annual disbursement vintages remain separate. "
            "No pooled baseline is automatically selected."
        ),
        (
            "Fractions use 0.025 for 2.5%. "
            "Format them as percentages in Excel."
        ),
        (
            "Outcomes are reported charge-offs and repayments, "
            "not delinquency, lifetime PD or early prepayment."
        ),
        (
            "The same records recur across dimension families "
            "and horizons. Never add those counts together."
        ),
        (
            "Small-sample (<200) and low-event (<10) flags "
            "are review heuristics. Low-event groups are not "
            "automatically dropped or replaced."
        ),
        (
            "Wilson intervals are illustrative binomial intervals. "
            "They do not adjust for clustering, duplicates, "
            "exclusions or economic shifts."
        ),
        (
            "Portfolio reference keys identify broader "
            "same-vintage/product/horizon benchmarks. "
            "They do not implement an automatic fallback."
        ),
        (
            "Lender IDs are not reconciled parent-bank groups. "
            "Industry comparisons are not adjusted for borrower mix."
        ),
        (
            "Amounts are original approvals, not outstanding "
            "balances, disbursements or realized bank losses."
        ),
    ]

    staged_csv = None

    try:
        connection.execute("BEGIN")

        window_start, snapshot = connection.execute(
            """
            SELECT window_start, window_end
            FROM run_config
            """
        ).fetchone()

        if not args.fred_only:
            fully_observable = connection.execute(
                """
                SELECT
                    CAST(? AS DATE) + INTERVAL '36 months'
                    <= CAST(? AS DATE)
                """,
                [args.risk_end, snapshot],
            ).fetchone()[0]

            if not fully_observable:
                raise ValueError(
                    "Historical end does not allow "
                    "full 36-month follow-up."
                )

            connection.execute(
                """
                CREATE OR REPLACE TABLE risk_config (
                    risk_start DATE,
                    risk_end DATE,
                    created_utc VARCHAR
                )
                """
            )

            connection.execute(
                "INSERT INTO risk_config VALUES (?, ?, ?)",
                [
                    args.risk_start,
                    args.risk_end,
                    datetime.now(timezone.utc).isoformat(),
                ],
            )

            connection.execute(
                args.sql.read_text(encoding="utf-8")
            )

            csv_rows = connection.execute(
                "SELECT COUNT(*) FROM vw_risk_assumptions"
            ).fetchone()[0]

            unique_keys = connection.execute(
                """
                SELECT COUNT(DISTINCT risk_lookup_key)
                FROM vw_risk_assumptions
                """
            ).fetchone()[0]

            invalid_rows = connection.execute(
                """
                SELECT COUNT(*)
                FROM vw_risk_assumptions

                WHERE chargeoff_records + repaid_records
                    > sample_records

                    OR wilson_lower_fraction < 0
                    OR wilson_upper_fraction > 1
                """
            ).fetchone()[0]

            if (
                not csv_rows
                or csv_rows != unique_keys
                or invalid_rows
            ):
                raise AssertionError(
                    "Risk keys, event counts "
                    "or interval bounds failed."
                )

            population_count = connection.execute(
                "SELECT COUNT(*) FROM vw_risk_population"
            ).fetchone()[0]

            totals = connection.execute(
                """
                SELECT
                    dimension,
                    horizon_months,
                    SUM(sample_records)

                FROM vw_risk_assumptions

                GROUP BY
                    dimension,
                    horizon_months
                """
            ).fetchall()

            if (
                len(totals) != 15
                or any(
                    row[2] != population_count
                    for row in totals
                )
            ):
                raise AssertionError(
                    "Segment denominators do not reconcile."
                )

            descriptor, temporary_name = tempfile.mkstemp(
                prefix="risk_",
                suffix=".part",
                dir=output_path.parent,
            )

            os.close(descriptor)

            staged_csv = Path(temporary_name)
            staged_csv.unlink()

            connection.execute(
                f"""
                COPY (
                    SELECT *
                    FROM vw_risk_assumptions

                    ORDER BY
                        dimension,
                        segment,
                        disbursement_fiscal_year,
                        revolver_indicator,
                        horizon_months
                )

                TO {literal(staged_csv)}

                (FORMAT CSV, HEADER)
                """
            )

            loaded_counts = connection.execute(
                f"""
                SELECT
                    COUNT(*),
                    COUNT(DISTINCT risk_lookup_key)

                FROM read_csv(
                    {literal(staged_csv)},
                    all_varchar = true
                )
                """
            ).fetchone()

            if loaded_counts != (csv_rows, csv_rows):
                raise AssertionError(
                    "CSV record/key validation failed."
                )

            notes.append(
                f"PASS: {population_count:,} historical records "
                "reconcile across five dimensions "
                "and three horizons. "
                f"CSV rows: {csv_rows:,}. Lookup keys unique."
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

        if not args.fred_only:
            table(
                (
                    "PORTFOLIO REFERENCE: "
                    "separate vintage/product/horizon"
                ),
                """
                SELECT *
                FROM vw_risk_assumptions

                WHERE dimension = 'Portfolio'

                ORDER BY
                    disbursement_fiscal_year,
                    revolver_indicator,
                    horizon_months
                """,
            )

            table(
                "INDUSTRY TERM LOANS: 36-month observed outcomes",
                """
                SELECT *
                FROM vw_risk_assumptions

                WHERE dimension = 'Industry'
                    AND revolver_indicator = 'N'
                    AND horizon_months = 36

                ORDER BY
                    disbursement_fiscal_year,
                    sample_records DESC
                """,
            )

        if args.with_fred or args.fred_only:
            raw_path = download_fred(
                root,
                connection,
                min(args.risk_start, window_start),
                snapshot,
            )

            notes.extend(
                [
                    "FRED raw snapshot: " + raw_path,
                    (
                        "FRED fetched through the SBA snapshot "
                        "with a seven-day lookback allowance. "
                        "Observations are currently revised data, "
                        "not historical publication vintages."
                    ),
                    (
                        "Initial-rate gaps are approval-date "
                        "benchmark proxies. DFF is not actual "
                        "funding cost; DPRIME is not a verified "
                        "contractual base; DGS10 is not WACC."
                    ),
                ]
            )

            table(
                "FRED COVERAGE",
                """
                SELECT
                    series,
                    COUNT(*) AS records,
                    MIN(observation_date) AS first_date,
                    MAX(observation_date) AS last_date

                FROM fred_rates

                GROUP BY series
                """,
            )

            table(
                "INITIAL PRICING BENCHMARK PROXIES",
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
                "FRED not downloaded in this run. "
                "Use --with-fred when ready."
            )

        connection.execute("COMMIT")

        if staged_csv:
            os.replace(staged_csv, output_path)
            staged_csv = None

        report_path.write_text(
            "\n\n".join(notes) + "\n",
            encoding="utf-8",
        )

    except Exception:
        try:
            connection.execute("ROLLBACK")
        except Exception:
            pass

        raise

    finally:
        connection.close()

        if staged_csv and staged_csv.exists():
            staged_csv.unlink()

    if not args.fred_only:
        print(f"Saved: {output_path.resolve()}")

    print(
        f"Saved one TXT report: {report_path.resolve()}"
    )

    print("Existing sba_clean.csv unchanged.")


if __name__ == "__main__":
    main()
