import argparse
import csv
import hashlib
import json
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb


def sha256(path):
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)

    return digest.hexdigest()


def literal(value):
    """Quote a SQL string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def identifier(value):
    """Quote a SQL identifier."""
    return '"' + value.replace('"', '""') + '"'


def main():
    project_root = Path(__file__).resolve().parent.parent

    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--raw-dir",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--project-dir",
        type=Path,
        default=project_root,
    )

    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        default=date(2023, 10, 1),
    )

    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=date(2026, 9, 30),
    )

    parser.add_argument(
        "--replace",
        action="store_true",
        help="Rebuild existing processed outputs after validation.",
    )

    args = parser.parse_args()

    if args.start > args.end:
        parser.error("Start must not exceed end.")

    files = sorted(
        args.raw_dir.resolve().glob("FOIA_7a_*.csv")
    )

    if not files:
        parser.error("No SBA 7(a) source CSVs found.")

    sql_path = args.project_dir / "sql" / "clean_sba.sql"
    sql = sql_path.read_text(encoding="utf-8")

    processed_dir = args.project_dir / "data" / "processed"
    report_path = (
        args.project_dir / "reports" / "cleaning_validation.txt"
    )

    processed_dir.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    targets = [
        processed_dir / "sba.duckdb",
        processed_dir / "sba_clean.csv",
        report_path,
    ]

    if not args.replace and any(path.exists() for path in targets):
        parser.error(
            "Processed outputs already exist. "
            "Use --replace only when you intend to rebuild them."
        )

    manifest_path = args.raw_dir / "manifest.json"

    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.exists()
        else None
    )

    manifest_records = (
        {
            entry["filename"]: entry
            for entry in manifest["files"]
        }
        if manifest
        else {}
    )

    if manifest and manifest.get("status") != "complete":
        raise ValueError("Source download manifest is not complete.")

    notes = [
        "SBA CLEANING VALIDATION",
        "Generated UTC: " + datetime.now(timezone.utc).isoformat(),
        f"DuckDB version: {duckdb.__version__}",
        f"Reporting window, inclusive: {args.start} through {args.end}",
        "SQL SHA256: " + sha256(sql_path),
        (
            "CSV scope: recent approval OR recent first disbursement. "
            "Each source record is exported once."
        ),
        (
            "Cancelled and undisbursed records remain available for "
            "approval reporting. Apply the relevant eligibility flags."
        ),
        (
            "All source records remain in the database. "
            "No records are automatically deduplicated."
        ),
        "No missing dates, rates or amounts are imputed.",
        (
            "Blank CSV cells represent NULL, not zero. "
            "Import identifiers and NAICS codes as Text in Excel."
        ),
        (
            "Interest rates are percentage points: "
            "10 means 10%, not 1000%."
        ),
        (
            "EXEMPT does not establish that a loan is performing. "
            "LocationID identifies the lender."
        ),
        (
            "Source record IDs are provenance references, "
            "not unique SBA loan identifiers."
        ),
        (
            "Financial eligibility identifies usable inputs for a "
            "hypothetical model, not verified bank cash flows."
        ),
        (
            "Terms over 360 months are held out of the baseline "
            "financial model for review."
        ),
        (
            "Long disbursement gaps are flagged but not "
            "automatically excluded."
        ),
        (
            "Original borrower-age labels are preserved. "
            "Historical category boundaries differ."
        ),
        (
            "NAICS sector prefixes are not a historical "
            "classification concordance."
        ),
        (
            "Secondary-market blanks remain unknown. "
            "Approval exposure is not realized bank loss."
        ),
        (
            "View populations and quality flags overlap. "
            "Do not sum their counts as separate populations."
        ),
        (
            "Events after the snapshot are excluded from credit "
            "timing. No earlier event date is inferred."
        ),
        (
            "Historical term and pricing fields may reflect updates; "
            "availability at underwriting has not been established."
        ),
    ]

    with tempfile.TemporaryDirectory(
        prefix="sba_build_",
        dir=processed_dir,
    ) as temporary_name:

        temporary_dir = Path(temporary_name)

        database_path = temporary_dir / "sba.duckdb"
        csv_path = temporary_dir / "sba_clean.csv"

        connection = duckdb.connect(str(database_path))

        try:
            connection.execute("SET threads = 1")
            connection.execute(
                "SET preserve_insertion_order = true"
            )

            connection.execute(
                """
                CREATE TABLE input_manifest (
                    filename VARCHAR,
                    source_path VARCHAR,
                    size_bytes BIGINT,
                    sha256 VARCHAR,
                    manifest_verified BOOLEAN,
                    rows BIGINT
                )
                """
            )

            expected_columns = None

            for file_index, path in enumerate(files):
                print(
                    f"Importing {path.name}",
                    flush=True,
                )

                with path.open(
                    encoding="utf-8-sig",
                    newline="",
                ) as stream:
                    columns = next(csv.reader(stream))

                if expected_columns is None:
                    expected_columns = columns

                elif columns != expected_columns:
                    raise ValueError(
                        "Source schemas differ. "
                        "Inspect before combining."
                    )

                file_hash = sha256(path)
                verified = False

                if manifest:
                    entry = manifest_records.get(path.name)

                    if (
                        not entry
                        or entry["sha256"] != file_hash
                        or entry["size_bytes"] != path.stat().st_size
                    ):
                        raise ValueError(
                            f"Source checksum/size mismatch: {path.name}"
                        )

                    verified = True

                source_query = (
                    f"read_csv({literal(path)}, "
                    "all_varchar = true, "
                    "header = true, "
                    "parallel = false)"
                )

                # Serial CSV scan provides a source-record reference.
                # This counts CSV records, not physical text lines.
                connection.execute(
                    f"""
                    CREATE TEMP TABLE imported AS
                    SELECT
                        ROW_NUMBER() OVER () AS source_row_number,
                        *
                    FROM {source_query}
                    """
                )

                row_count = connection.execute(
                    "SELECT COUNT(*) FROM imported"
                ).fetchone()[0]

                packed_columns = ",".join(
                    f"{identifier(column)} := {identifier(column)}"
                    for column in columns
                )

                import_query = (
                    f"SELECT {literal(path.name)} AS source_file, "
                    "*, "
                    f"sha256(to_json(struct_pack({packed_columns}))) "
                    "AS source_record_hash "
                    "FROM imported"
                )

                if file_index == 0:
                    connection.execute(
                        "CREATE TABLE raw_sba AS " + import_query
                    )
                else:
                    connection.execute(
                        "INSERT INTO raw_sba " + import_query
                    )

                connection.execute("DROP TABLE imported")

                connection.execute(
                    """
                    INSERT INTO input_manifest
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        path.name,
                        str(path),
                        path.stat().st_size,
                        file_hash,
                        verified,
                        row_count,
                    ],
                )

                notes.append(
                    f"Source: {path.name}\n"
                    f"Records: {row_count:,}\n"
                    f"SHA256: {file_hash}\n"
                    f"Download manifest verified: {verified}"
                )

            connection.execute(
                """
                CREATE TABLE run_config (
                    window_start DATE,
                    window_end DATE,
                    created_utc VARCHAR,
                    sql_sha256 VARCHAR
                )
                """
            )

            connection.execute(
                "INSERT INTO run_config VALUES (?, ?, ?, ?)",
                [
                    args.start,
                    args.end,
                    datetime.now(timezone.utc).isoformat(),
                    sha256(sql_path),
                ],
            )

            print(
                "Applying SQL standardization and eligibility rules",
                flush=True,
            )

            connection.execute(sql)

            def check(label, condition):
                if not condition:
                    raise AssertionError(
                        f"Validation failed: {label}"
                    )

                notes.append(f"PASS: {label}")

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

            raw_count, raw_amount = connection.execute(
                """
                SELECT
                    COUNT(*),
                    SUM(
                        TRY_CAST(
                            GrossApproval AS DECIMAL(20, 2)
                        )
                    )
                FROM raw_sba
                """
            ).fetchone()

            clean_count, clean_amount = connection.execute(
                """
                SELECT COUNT(*), SUM(gross_approval)
                FROM sba_clean
                """
            ).fetchone()

            check(
                "All source records retained in database",
                raw_count == clean_count,
            )

            check(
                "Gross approval total preserved in database",
                raw_amount == clean_amount,
            )

            check(
                "Provenance IDs unique",
                connection.execute(
                    """
                    SELECT
                        COUNT(*) =
                        COUNT(DISTINCT source_record_id)
                    FROM sba_clean
                    """
                ).fetchone()[0],
            )

            check(
                "No inspected date/numeric conversion failures",
                connection.execute(
                    """
                    SELECT
                        COALESCE(SUM(parse_failure_count), 0) = 0
                    FROM sba_clean
                    """
                ).fetchone()[0],
            )

            check(
                "Snapshots match the reporting cutoff",
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM sba_clean
                    WHERE snapshot_date IS NULL
                        OR snapshot_date <> ?
                    """,
                    [args.end],
                ).fetchone()[0] == 0,
            )

            check(
                "Credit timing excludes invalid event dates",
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM sba_clean
                    WHERE credit_timing_eligible
                        AND (
                            flag_chargeoff_after_snapshot
                            OR flag_paid_after_snapshot
                            OR flag_chargeoff_without_date
                            OR flag_paid_without_date
                            OR flag_paid_before_disbursement
                            OR flag_chargeoff_before_disbursement
                        )
                    """
                ).fetchone()[0] == 0,
            )

            check(
                "Financial inputs exclude invalid terms/rates and revolvers",
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM sba_clean
                    WHERE financial_input_eligible
                        AND (
                            revolver_indicator <> 'N'
                            OR flag_invalid_rate
                            OR flag_invalid_term
                            OR flag_term_over_360_review
                        )
                    """
                ).fetchone()[0] == 0,
            )

            export_count = connection.execute(
                "SELECT COUNT(*) FROM vw_sba_recent"
            ).fetchone()[0]

            check(
                "CSV fits one Excel worksheet including header",
                0 < export_count <= 1_048_575,
            )

            table(
                "Population reconciliation: overlapping views; do not add",
                """
                SELECT
                    'all database records' AS population,
                    COUNT(*) AS rows,
                    SUM(gross_approval) AS approval_dollars
                FROM sba_clean

                UNION ALL

                SELECT
                    'recent CSV union',
                    COUNT(*),
                    SUM(gross_approval)
                FROM vw_sba_recent

                UNION ALL

                SELECT
                    'outside recent CSV',
                    COUNT(*),
                    SUM(gross_approval)
                FROM sba_clean
                WHERE NOT (
                    approved_in_window OR disbursed_in_window
                )

                UNION ALL

                SELECT
                    'approval window all statuses',
                    COUNT(*),
                    SUM(gross_approval)
                FROM sba_clean
                WHERE approved_in_window

                UNION ALL

                SELECT
                    'disbursement window all statuses',
                    COUNT(*),
                    SUM(gross_approval)
                FROM sba_clean
                WHERE disbursed_in_window

                UNION ALL

                SELECT
                    'eligible recent approvals',
                    COUNT(*),
                    SUM(gross_approval)
                FROM vw_approval_activity

                UNION ALL

                SELECT
                    'eligible recent funded',
                    COUNT(*),
                    SUM(gross_approval)
                FROM vw_recent_funded

                UNION ALL

                SELECT
                    'eligible historical credit timing',
                    COUNT(*),
                    SUM(gross_approval)
                FROM vw_credit_history

                UNION ALL

                SELECT
                    'eligible recent financial inputs',
                    COUNT(*),
                    SUM(gross_approval)
                FROM vw_recent_financial_inputs
                """,
            )

            table(
                "Recent CSV by status and eligibility",
                """
                SELECT
                    loan_status,
                    COUNT(*) AS rows,

                    COUNT(*) FILTER (
                        WHERE funded_analysis_eligible
                    ) AS eligible_funded,

                    COUNT(*) FILTER (
                        WHERE credit_timing_eligible
                    ) AS eligible_timing,

                    COUNT(*) FILTER (
                        WHERE financial_input_eligible
                    ) AS eligible_financial

                FROM vw_sba_recent
                GROUP BY loan_status
                ORDER BY loan_status
                """,
            )

            flags = [
                row[0]
                for row in connection.execute(
                    "DESCRIBE sba_clean"
                ).fetchall()
                if row[0].startswith("flag_")
            ]

            for flag in flags:
                table(
                    f"Quality flag: {flag}",
                    f"""
                    SELECT
                        'all records' AS scope,
                        COUNT(*) AS flagged_rows,
                        COALESCE(
                            SUM(gross_approval), 0
                        ) AS approval_dollars
                    FROM sba_clean
                    WHERE {flag}

                    UNION ALL

                    SELECT
                        'recent CSV',
                        COUNT(*),
                        COALESCE(SUM(gross_approval), 0)
                    FROM vw_sba_recent
                    WHERE {flag}
                    """,
                )

            waterfall_steps = [
                (
                    "recent disbursements",
                    "disbursed_in_window",
                ),
                (
                    "valid funded dates and approval amounts",
                    "funded_analysis_eligible",
                ),
                (
                    "nonrevolving term loans",
                    "revolver_indicator = 'N'",
                ),
                (
                    "usable pricing",
                    """
                    NOT flag_invalid_rate
                    AND rate_type IN ('F', 'V')
                    """,
                ),
                (
                    "usable term",
                    """
                    NOT flag_invalid_term
                    AND NOT flag_term_over_360_review
                    """,
                ),
                (
                    "usable outcome and loss inputs",
                    "financial_input_eligible",
                ),
            ]

            notes.append(
                "Cumulative financial-input waterfall: "
                "retained records / approval dollars; "
                "removed at each step"
            )

            where_clause = "TRUE"
            previous_count = None
            previous_amount = None

            for label, condition in waterfall_steps:
                where_clause += f" AND ({condition})"

                rows, amount = connection.execute(
                    f"""
                    SELECT
                        COUNT(*),
                        COALESCE(SUM(gross_approval), 0)
                    FROM sba_clean
                    WHERE {where_clause}
                    """
                ).fetchone()

                removed_count = (
                    None
                    if previous_count is None
                    else previous_count - rows
                )

                removed_amount = (
                    None
                    if previous_amount is None
                    else previous_amount - amount
                )

                notes.append(
                    f"{label}: {rows} / {amount}; "
                    f"removed this step: "
                    f"{removed_count} / {removed_amount}"
                )

                previous_count = rows
                previous_amount = amount

            print("Exporting one cleaned CSV", flush=True)

            connection.execute(
                f"""
                COPY (
                    SELECT *
                    FROM vw_sba_recent
                    ORDER BY source_file, source_row_number
                )
                TO {literal(csv_path)}
                (HEADER, DELIMITER ',')
                """
            )

            connection.execute(
                f"""
                CREATE TEMP TABLE csv_check AS
                SELECT *
                FROM read_csv(
                    {literal(csv_path)},
                    all_varchar = true,
                    header = true
                )
                """
            )

            check(
                "CSV record count matches export view",
                connection.execute(
                    "SELECT COUNT(*) FROM csv_check"
                ).fetchone()[0] == export_count,
            )

            csv_amount = connection.execute(
                """
                SELECT SUM(
                    TRY_CAST(
                        gross_approval AS DECIMAL(20, 2)
                    )
                )
                FROM csv_check
                """
            ).fetchone()[0]

            expected_amount = connection.execute(
                """
                SELECT SUM(gross_approval)
                FROM vw_sba_recent
                """
            ).fetchone()[0]

            check(
                "CSV approval dollars reconcile",
                csv_amount == expected_amount,
            )

            check(
                "CSV provenance IDs remain unique",
                connection.execute(
                    """
                    SELECT
                        COUNT(*) =
                        COUNT(DISTINCT source_record_id)
                    FROM csv_check
                    """
                ).fetchone()[0],
            )

            schema = connection.execute(
                "DESCRIBE vw_sba_recent"
            ).fetchall()

            typed_columns = ",".join(
                f"CAST({identifier(row[0])} AS {row[1]}) "
                f"AS {identifier(row[0])}"
                for row in schema
            )

            connection.execute(
                "CREATE TEMP VIEW csv_typed AS "
                f"SELECT {typed_columns} FROM csv_check"
            )

            differences = connection.execute(
                """
                SELECT COUNT(*)
                FROM (
                    (
                        SELECT * FROM csv_typed
                        EXCEPT ALL
                        SELECT * FROM vw_sba_recent
                    )

                    UNION ALL

                    (
                        SELECT * FROM vw_sba_recent
                        EXCEPT ALL
                        SELECT * FROM csv_typed
                    )
                ) differences
                """
            ).fetchone()[0]

            check(
                "Every CSV field and record matches the database",
                differences == 0,
            )

            table(
                "CSV schema: cleaning rules are in sql/clean_sba.sql",
                "DESCRIBE vw_sba_recent",
            )

            notes.append(
                f"CSV records: {export_count:,}\n"
                f"CSV columns: {len(schema)}\n"
                f"CSV SHA256: {sha256(csv_path)}"
            )

            connection.execute("DROP TABLE csv_check")
            connection.execute("CHECKPOINT")

        finally:
            connection.close()

        notes.append(
            "All checks passed. No estimated income, PD, "
            "guarantee recoveries or bank profits were created."
        )

        temporary_report = (
            temporary_dir / "cleaning_validation.txt"
        )

        temporary_report.write_text(
            "\n\n".join(notes) + "\n",
            encoding="utf-8",
        )

        for source, target in zip(
            [database_path, csv_path, temporary_report],
            targets,
        ):
            os.replace(source, target)

    for target in targets:
        print(f"Saved: {target.resolve()}")


if __name__ == "__main__":
    main()
