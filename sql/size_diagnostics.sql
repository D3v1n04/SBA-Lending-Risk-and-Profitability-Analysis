CREATE OR REPLACE VIEW vw_size_diagnostic_records AS
SELECT
    p.*,
    d.dimension,
    d.industry,
    d.size_tier,
    CASE
        WHEN loan_status = 'CHGOFF' THEN chargeoff_date
        WHEN loan_status = 'PIF' THEN paid_in_full_date
    END AS event_date
FROM vw_risk_population p
CROSS JOIN LATERAL (
    VALUES
        ('Portfolio', 'All', 'All'),
        ('Loan size', 'All', loan_size_tier),
        ('Industry and size', industry_sector, loan_size_tier)
) d(dimension, industry, size_tier)
WHERE revolver_indicator = 'N';


CREATE OR REPLACE VIEW vw_size_monthly_diagnostics AS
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
    FROM vw_size_diagnostic_records p
    CROSS JOIN range(1, 37) m(month_number)
),
marked AS (
    SELECT
        *,
        event_date IS NULL
            OR event_date > period_start
            OR month_number = 1 AS beginning_record,
        coalesce(
            event_date <= period_end
            AND (
                event_date > period_start
                OR (
                    month_number = 1
                    AND event_date >= period_start
                )
            ),
            FALSE
        ) AS event_in_month
    FROM periods
),
grouped AS (
    SELECT
        dimension,
        industry,
        size_tier,
        disbursement_fiscal_year,
        month_number,

        count(*) AS cohort_records,
        sum(gross_approval) AS cohort_original_approval_dollars,

        count(*) FILTER (
            WHERE beginning_record
        ) AS beginning_records,

        coalesce(
            sum(gross_approval) FILTER (
                WHERE beginning_record
            ),
            0
        ) AS beginning_original_approval_dollars,

        count(*) FILTER (
            WHERE event_in_month AND loan_status = 'CHGOFF'
        ) AS monthly_chargeoff_records,

        count(*) FILTER (
            WHERE event_in_month AND loan_status = 'PIF'
        ) AS monthly_repaid_records,

        coalesce(
            sum(gross_approval) FILTER (
                WHERE event_in_month AND loan_status = 'CHGOFF'
            ),
            0
        ) AS monthly_chargeoff_original_approval_dollars,

        coalesce(
            sum(gross_approval) FILTER (
                WHERE event_in_month AND loan_status = 'PIF'
            ),
            0
        ) AS monthly_repaid_original_approval_dollars,

        count(*) FILTER (
            WHERE event_in_month
                AND loan_status = 'CHGOFF'
                AND gross_chargeoff_amount > 0
        ) AS monthly_chargeoffs_with_positive_amount,

        coalesce(
            sum(gross_chargeoff_amount) FILTER (
                WHERE event_in_month
                    AND loan_status = 'CHGOFF'
                    AND gross_chargeoff_amount > 0
            ),
            0
        ) AS monthly_reported_gross_chargeoff_dollars,

        coalesce(
            sum(gross_approval) FILTER (
                WHERE event_in_month
                    AND loan_status = 'CHGOFF'
                    AND gross_chargeoff_amount > 0
            ),
            0
        ) AS monthly_original_approval_for_positive_chargeoffs,

        count(*) FILTER (
            WHERE event_in_month
                AND loan_status = 'CHGOFF'
                AND gross_chargeoff_amount > gross_approval
        ) AS monthly_amount_above_approval_records,

        count(*) FILTER (
            WHERE NOT financial_input_eligible
        ) AS financial_input_ineligible_records

    FROM marked
    GROUP BY
        dimension,
        industry,
        size_tier,
        disbursement_fiscal_year,
        month_number
)
SELECT
    *,

    beginning_records
        - monthly_chargeoff_records
        - monthly_repaid_records AS ending_records,

    beginning_original_approval_dollars
        - monthly_chargeoff_original_approval_dollars
        - monthly_repaid_original_approval_dollars
        AS ending_original_approval_dollars,

    monthly_chargeoff_records::DOUBLE
        / nullif(beginning_records, 0)
        AS count_conditional_chargeoff_fraction,

    monthly_chargeoff_original_approval_dollars
        / nullif(beginning_original_approval_dollars, 0)
        AS original_approval_weighted_conditional_chargeoff_fraction,

    monthly_repaid_original_approval_dollars
        / nullif(beginning_original_approval_dollars, 0)
        AS original_approval_weighted_conditional_repayment_fraction

FROM grouped;


CREATE OR REPLACE VIEW vw_size_36m_diagnostics AS
WITH totals AS (
    SELECT
        dimension,
        industry,
        size_tier,
        disbursement_fiscal_year,

        max(cohort_records) AS cohort_records,

        max(cohort_original_approval_dollars)
            AS cohort_original_approval_dollars,

        sum(monthly_chargeoff_records) AS chargeoff_records,
        sum(monthly_repaid_records) AS repaid_records,

        sum(monthly_chargeoff_original_approval_dollars)
            AS chargeoff_original_approval_dollars,

        sum(monthly_chargeoffs_with_positive_amount)
            AS positive_amount_chargeoffs,

        sum(monthly_reported_gross_chargeoff_dollars)
            AS reported_gross_chargeoff_dollars,

        sum(monthly_original_approval_for_positive_chargeoffs)
            AS matching_original_approval_dollars,

        sum(monthly_amount_above_approval_records)
            AS amount_above_approval_records,

        max(financial_input_ineligible_records)
            AS financial_input_ineligible_records

    FROM vw_size_monthly_diagnostics
    GROUP BY
        dimension,
        industry,
        size_tier,
        disbursement_fiscal_year
)
SELECT
    *,

    chargeoff_records::DOUBLE / cohort_records
        AS record_chargeoff_fraction,

    chargeoff_original_approval_dollars
        / cohort_original_approval_dollars
        AS original_approval_event_fraction,

    reported_gross_chargeoff_dollars
        / cohort_original_approval_dollars
        AS gross_chargeoff_to_cohort_approval,

    cohort_original_approval_dollars / cohort_records
        AS average_original_approval,

    matching_original_approval_dollars
        / nullif(positive_amount_chargeoffs, 0)
        AS average_original_approval_of_positive_chargeoffs,

    reported_gross_chargeoff_dollars
        / nullif(matching_original_approval_dollars, 0)
        AS chargeoff_to_matching_original_approval,

    (
        matching_original_approval_dollars
        / nullif(positive_amount_chargeoffs, 0)
    ) / (
        cohort_original_approval_dollars / cohort_records
    ) AS positive_chargeoff_loan_size_factor,

    cohort_records < 200 AS small_sample_review,
    chargeoff_records < 10 AS low_event_count_review

FROM totals;
