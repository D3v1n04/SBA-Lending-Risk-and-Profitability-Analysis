-- Fields for analysis

CREATE OR REPLACE VIEW vw_sba_analysis AS
SELECT
    *,

    CAST(
        DATE_TRUNC('quarter', approval_date) AS DATE
    ) AS approval_quarter,

    CAST(
        DATE_TRUNC('quarter', first_disbursement_date) AS DATE
    ) AS disbursement_quarter,

    CASE
        WHEN gross_approval IS NULL OR gross_approval <= 0
            THEN 'Unknown/invalid'
        WHEN gross_approval <= 150000
            THEN '01: Up to $150k'
        WHEN gross_approval <= 500000
            THEN '02: $150k-$500k'
        WHEN gross_approval <= 1000000
            THEN '03: $500k-$1m'
        WHEN gross_approval <= 2000000
            THEN '04: $1m-$2m'
        ELSE '05: Over $2m'
    END AS loan_size_tier,

    CASE
        WHEN naics_sector_code IN ('31', '32', '33')
            THEN '31-33'
        WHEN naics_sector_code IN ('44', '45')
            THEN '44-45'
        WHEN naics_sector_code IN ('48', '49')
            THEN '48-49'
        WHEN naics_sector_code IN (
            '11', '21', '22', '23', '42',
            '51', '52', '53', '54', '55',
            '56', '61', '62', '71', '72', '81', '92'
        )
            THEN naics_sector_code
        ELSE 'Unknown'
    END AS industry_sector,

    CASE
        WHEN NOT flag_invalid_rate
            AND rate_type IN ('F', 'V')
        THEN initial_interest_rate_pct
    END AS usable_initial_rate_pct

FROM sba_clean;


-- Question 1: quarterly approvals, including cancellations
-- and commitments, with those statuses identified separately.

CREATE OR REPLACE VIEW vw_quarterly_approvals AS
SELECT
    approval_quarter,
    COUNT(*) AS approval_records,
    SUM(gross_approval) AS approval_dollars,

    ROUND(
        AVG(gross_approval), 2
    ) AS average_approval,

    COUNT(*) FILTER (
        WHERE loan_status = 'CANCLD'
    ) AS cancelled_records,

    COUNT(*) FILTER (
        WHERE loan_status = 'COMMIT'
    ) AS undisbursed_records,

    COUNT(*) FILTER (
        WHERE funded_status
    ) AS funded_status_records

FROM vw_sba_analysis

WHERE approved_in_window
    AND approval_reporting_eligible

GROUP BY approval_quarter;


-- Question 1: quarterly funded lending and initial pricing.
-- Approval dollars are not actual disbursed amounts.

CREATE OR REPLACE VIEW vw_quarterly_funded AS
SELECT
    disbursement_quarter,
    COUNT(*) AS funded_records,
    SUM(gross_approval) AS approval_dollars,

    ROUND(
        AVG(gross_approval), 2
    ) AS average_approval,

    COUNT(
        usable_initial_rate_pct
    ) AS priced_records,

    ROUND(
        AVG(usable_initial_rate_pct), 3
    ) AS mean_initial_rate_pct,

    ROUND(
        SUM(gross_approval * usable_initial_rate_pct)
        /
        NULLIF(
            SUM(gross_approval) FILTER (
                WHERE usable_initial_rate_pct IS NOT NULL
            ),
            0
        ),
        3
    ) AS approval_weighted_initial_rate_pct,

    COUNT(*) FILTER (
        WHERE rate_type = 'V'
    ) AS variable_rate_records,

    COUNT(*) FILTER (
        WHERE revolver_indicator = 'Y'
    ) AS revolving_records

FROM vw_sba_analysis

WHERE disbursed_in_window
    AND funded_analysis_eligible

GROUP BY disbursement_quarter;


-- Questions 3 and 4: segment mix and pricing.
-- Keep revolving and term products separate.

CREATE OR REPLACE VIEW vw_recent_segment_mix AS
SELECT
    industry_sector,
    loan_size_tier,
    business_stage,
    revolver_indicator,

    COUNT(*) AS funded_records,
    SUM(gross_approval) AS approval_dollars,

    COUNT(
        usable_initial_rate_pct
    ) AS priced_records,

    ROUND(
        SUM(gross_approval * usable_initial_rate_pct)
        /
        NULLIF(
            SUM(gross_approval) FILTER (
                WHERE usable_initial_rate_pct IS NOT NULL
            ),
            0
        ),
        3
    ) AS approval_weighted_initial_rate_pct

FROM vw_sba_analysis

WHERE disbursed_in_window
    AND funded_analysis_eligible

GROUP BY
    industry_sector,
    loan_size_tier,
    business_stage,
    revolver_indicator;


-- Question 2: outcomes at comparable observation horizons.
--
-- Only include records with enough potential follow-up.
-- Retain paid-in-full records in the denominator.
-- Keep origination vintages and products separate.
--
-- These are observed cumulative proportions, not lifetime PD.

CREATE OR REPLACE VIEW vw_cohort_outcomes AS

WITH eligible AS (
    SELECT
        a.*,
        h.months AS horizon_months,

        CAST(
            first_disbursement_date
                + h.months * INTERVAL '1 month'
            AS DATE
        ) AS horizon_date

    FROM vw_sba_analysis a

    CROSS JOIN (
        VALUES (12), (24), (36)
    ) h(months)

    WHERE credit_timing_eligible
),

mature AS (
    SELECT *
    FROM eligible
    WHERE horizon_date <= snapshot_date
)

SELECT
    disbursement_quarter,
    revolver_indicator,
    horizon_months,

    COUNT(*) AS eligible_records,
    SUM(gross_approval) AS approval_dollars,

    COUNT(*) FILTER (
        WHERE loan_status = 'CHGOFF'
            AND chargeoff_date <= horizon_date
    ) AS chargeoffs_within_horizon,

    COUNT(*) FILTER (
        WHERE loan_status = 'PIF'
            AND paid_in_full_date <= horizon_date
    ) AS repayments_within_horizon,

    ROUND(
        100.0 * COUNT(*) FILTER (
            WHERE loan_status = 'CHGOFF'
                AND chargeoff_date <= horizon_date
        ) / COUNT(*),
        3
    ) AS observed_chargeoff_pct,

    ROUND(
        100.0 * COUNT(*) FILTER (
            WHERE loan_status = 'PIF'
                AND paid_in_full_date <= horizon_date
        ) / COUNT(*),
        3
    ) AS observed_repayment_pct

FROM mature

GROUP BY
    disbursement_quarter,
    revolver_indicator,
    horizon_months;