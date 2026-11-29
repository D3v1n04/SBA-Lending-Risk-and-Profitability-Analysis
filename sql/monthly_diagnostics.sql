-- Observed historical records only.
-- No modeled recoveries, guarantee payouts or future losses.

CREATE OR REPLACE VIEW vw_event_diagnostic_records AS
SELECT
    p.*,
    d.dimension,
    d.segment,

    CASE
        WHEN loan_status = 'CHGOFF'
            THEN chargeoff_date
        WHEN loan_status = 'PIF'
            THEN paid_in_full_date
    END AS event_date,

    CAST(
        first_disbursement_date + INTERVAL '36 months'
        AS DATE
    ) AS horizon_36_date

FROM vw_risk_population p

CROSS JOIN LATERAL (
    VALUES
        ('Portfolio', 'All'),
        ('Industry', industry_sector)
) d(dimension, segment);


CREATE OR REPLACE VIEW vw_monthly_event_counts AS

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

    FROM vw_event_diagnostic_records p

    CROSS JOIN RANGE(1, 37) m(month_number)
),

counts AS (
    SELECT
        dimension,
        segment,
        disbursement_fiscal_year,
        revolver_indicator,
        month_number,

        COUNT(*) AS cohort_records,

        COUNT(*) FILTER (
            WHERE event_date IS NULL
                OR event_date > period_start
                OR month_number = 1
        ) AS beginning_records,

        COUNT(*) FILTER (
            WHERE loan_status = 'CHGOFF'
                AND event_date <= period_end
                AND (
                    event_date > period_start
                    OR (
                        month_number = 1
                        AND event_date >= period_start
                    )
                )
        ) AS monthly_chargeoffs,

        COUNT(*) FILTER (
            WHERE loan_status = 'PIF'
                AND event_date <= period_end
                AND (
                    event_date > period_start
                    OR (
                        month_number = 1
                        AND event_date >= period_start
                    )
                )
        ) AS monthly_repayments

    FROM periods

    GROUP BY
        dimension,
        segment,
        disbursement_fiscal_year,
        revolver_indicator,
        month_number
)

SELECT
    *,

    beginning_records
        - monthly_chargeoffs
        - monthly_repayments
        AS ending_records,

    monthly_chargeoffs::DOUBLE
        / NULLIF(beginning_records, 0)
        AS conditional_chargeoff_fraction,

    monthly_repayments::DOUBLE
        / NULLIF(beginning_records, 0)
        AS conditional_repayment_fraction,

    SUM(monthly_chargeoffs) OVER w
        AS cumulative_chargeoffs,

    SUM(monthly_repayments) OVER w
        AS cumulative_repayments

FROM counts

WINDOW w AS (
    PARTITION BY
        dimension,
        segment,
        disbursement_fiscal_year,
        revolver_indicator

    ORDER BY month_number

    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
);


-- Gross charge-off / original approval is NOT LGD.
-- Exposure at default and recoveries are not available here.

CREATE OR REPLACE VIEW vw_chargeoff_amount_diagnostics AS

WITH events AS (
    SELECT
        *,

        loan_status = 'CHGOFF'
            AND event_date <= horizon_36_date
            AS charged_off_within_36,

        COALESCE(
            gross_chargeoff_amount > 0
            AND gross_approval > 0,
            FALSE
        ) AS usable_amount

    FROM vw_event_diagnostic_records
)

SELECT
    dimension,
    segment,
    disbursement_fiscal_year,
    revolver_indicator,

    COUNT(*) AS cohort_records,

    COUNT(*) FILTER (
        WHERE charged_off_within_36
    ) AS chargeoff_records,

    COUNT(*) FILTER (
        WHERE charged_off_within_36
            AND usable_amount
    ) AS usable_amount_records,

    SUM(gross_chargeoff_amount) FILTER (
        WHERE charged_off_within_36
            AND usable_amount
    ) AS reported_gross_chargeoff_dollars,

    SUM(gross_approval) FILTER (
        WHERE charged_off_within_36
            AND usable_amount
    ) AS original_approval_dollars_for_same_records,

    SUM(gross_chargeoff_amount) FILTER (
        WHERE charged_off_within_36
            AND usable_amount
    )
    /
    NULLIF(
        SUM(gross_approval) FILTER (
            WHERE charged_off_within_36
                AND usable_amount
        ),
        0
    ) AS aggregate_chargeoff_to_original_approval,

    MEDIAN(
        gross_chargeoff_amount / gross_approval
    ) FILTER (
        WHERE charged_off_within_36
            AND usable_amount
    ) AS median_chargeoff_to_original_approval,

    COUNT(*) FILTER (
        WHERE charged_off_within_36
            AND usable_amount
            AND gross_chargeoff_amount > gross_approval
    ) AS amount_above_original_approval_records,

    COUNT(*) FILTER (
        WHERE NOT financial_input_eligible
    ) AS cohort_financial_input_ineligible_records

FROM events

GROUP BY
    dimension,
    segment,
    disbursement_fiscal_year,
    revolver_indicator;
