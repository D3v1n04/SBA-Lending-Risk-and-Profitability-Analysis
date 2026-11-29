-- Preserve all source records. Do not impute missing dates, rates or amounts.

CREATE TABLE sba_clean AS
WITH standardized AS (
    SELECT
        source_file,
        source_row_number,
        source_record_hash,

        COUNT(*) OVER (
            PARTITION BY source_record_hash
        ) AS identical_record_count,

        TRY_CAST(NULLIF(TRIM(AsOfDate), '') AS DATE)
            AS snapshot_date,

        TRY_CAST(NULLIF(TRIM(ApprovalDate), '') AS DATE)
            AS approval_date,

        TRY_CAST(NULLIF(TRIM(ApprovalFY), '') AS INTEGER)
            AS approval_fiscal_year,

        TRY_CAST(NULLIF(TRIM(FirstDisbursementDate), '') AS DATE)
            AS first_disbursement_date,

        TRY_CAST(NULLIF(TRIM(TermInMonths), '') AS DECIMAL(10, 2))
            AS term_months,

        TRY_CAST(NULLIF(TRIM(GrossApproval), '') AS DECIMAL(20, 2))
            AS gross_approval,

        TRY_CAST(
            NULLIF(TRIM(SBAGuaranteedApproval), '')
            AS DECIMAL(20, 2)
        ) AS guaranteed_approval,

        TRY_CAST(
            NULLIF(TRIM(GrossChargeOffAmount), '')
            AS DECIMAL(20, 2)
        ) AS gross_chargeoff_amount,

        TRY_CAST(
            NULLIF(TRIM(InitialInterestRate), '')
            AS DECIMAL(10, 4)
        ) AS initial_interest_rate_pct,

        UPPER(NULLIF(TRIM(FixedorVariableInterestInd), ''))
            AS rate_type,

        UPPER(
            REGEXP_REPLACE(TRIM(LoanStatus), '\s+', '', 'g')
        ) AS loan_status,

        TRY_CAST(NULLIF(TRIM(PaidInFullDate), '') AS DATE)
            AS paid_in_full_date,

        TRY_CAST(NULLIF(TRIM(ChargeOffDate), '') AS DATE)
            AS chargeoff_date,

        NULLIF(TRIM(NaicsCode), '') AS naics_code,
        NULLIF(TRIM(NaicsDescription), '') AS naics_description,
        NULLIF(TRIM(BusinessAge), '') AS business_age_original,
        UPPER(NULLIF(TRIM(BusinessType), '')) AS business_type,
        UPPER(NULLIF(TRIM(ProjectState), '')) AS project_state,

        NULLIF(TRIM(LocationID), '') AS lender_location_id,
        NULLIF(TRIM(BankName), '') AS bank_name,
        NULLIF(TRIM(BankFDICNumber), '') AS bank_fdic_number,
        NULLIF(TRIM(BankNCUANumber), '') AS bank_ncua_number,

        UPPER(NULLIF(TRIM(RevolverStatus), ''))
            AS revolver_indicator,

        UPPER(NULLIF(TRIM(SoldSecMrktInd), ''))
            AS secondary_market_sale_indicator,

        (
            (
                NULLIF(TRIM(AsOfDate), '') IS NOT NULL
                AND TRY_CAST(AsOfDate AS DATE) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(ApprovalDate), '') IS NOT NULL
                AND TRY_CAST(ApprovalDate AS DATE) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(FirstDisbursementDate), '') IS NOT NULL
                AND TRY_CAST(FirstDisbursementDate AS DATE) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(PaidInFullDate), '') IS NOT NULL
                AND TRY_CAST(PaidInFullDate AS DATE) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(ChargeOffDate), '') IS NOT NULL
                AND TRY_CAST(ChargeOffDate AS DATE) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(GrossApproval), '') IS NOT NULL
                AND TRY_CAST(
                    GrossApproval AS DECIMAL(20, 2)
                ) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(SBAGuaranteedApproval), '') IS NOT NULL
                AND TRY_CAST(
                    SBAGuaranteedApproval AS DECIMAL(20, 2)
                ) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(GrossChargeOffAmount), '') IS NOT NULL
                AND TRY_CAST(
                    GrossChargeOffAmount AS DECIMAL(20, 2)
                ) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(InitialInterestRate), '') IS NOT NULL
                AND TRY_CAST(
                    InitialInterestRate AS DECIMAL(10, 4)
                ) IS NULL
            )::INTEGER
            +
            (
                NULLIF(TRIM(TermInMonths), '') IS NOT NULL
                AND TRY_CAST(
                    TermInMonths AS DECIMAL(10, 2)
                ) IS NULL
            )::INTEGER
        ) AS parse_failure_count

    FROM raw_sba
),

flagged AS (
    SELECT
        *,

        source_file || ':' || source_row_number::VARCHAR
            AS source_record_id,

        LEFT(naics_code, 2) AS naics_sector_code,

        CASE
            WHEN business_age_original =
                'Startup, Loan Funds will Open Business'
                THEN 'Startup'

            WHEN business_age_original =
                'New Business or 2 years or less'
                THEN 'New: 2 years or less'

            WHEN business_age_original =
                'New, Less than 1 Year old'
                THEN 'New: less than 1 year (historical)'

            WHEN business_age_original IN (
                'Existing or more than 2 years old',
                'Existing, 5 or more years',
                'Less than 3 years old but at least 2',
                'Less than 4 years old but at least 3',
                'Less than 5 years old but at least 4'
            )
                THEN 'Existing: historical boundaries vary'

            WHEN business_age_original = 'Change of Ownership'
                THEN 'Change of ownership'

            WHEN business_age_original IS NULL
                OR business_age_original = 'Unanswered'
                THEN 'Unknown'

            ELSE 'Unmapped: review'
        END AS business_stage,

        guaranteed_approval / NULLIF(gross_approval, 0)
            AS guarantee_share,

        gross_approval - guaranteed_approval
            AS initial_unguaranteed_approval_exposure,

        COALESCE(
            approval_date BETWEEN c.window_start AND c.window_end,
            FALSE
        ) AS approved_in_window,

        COALESCE(
            first_disbursement_date
                BETWEEN c.window_start AND c.window_end,
            FALSE
        ) AS disbursed_in_window,

        COALESCE(
            loan_status IN ('EXEMPT', 'PIF', 'CHGOFF'),
            FALSE
        ) AS funded_status,

        COALESCE(
            loan_status NOT IN (
                'EXEMPT', 'PIF', 'CHGOFF', 'CANCLD', 'COMMIT'
            ),
            TRUE
        ) AS flag_unknown_status,

        first_disbursement_date IS NULL
            AS flag_missing_disbursement,

        COALESCE(
            first_disbursement_date < approval_date,
            FALSE
        ) AS flag_disbursement_before_approval,

        COALESCE(
            first_disbursement_date > snapshot_date,
            FALSE
        ) AS flag_disbursement_after_snapshot,

        COALESCE(
            chargeoff_date > snapshot_date,
            FALSE
        ) AS flag_chargeoff_after_snapshot,

        COALESCE(
            paid_in_full_date > snapshot_date,
            FALSE
        ) AS flag_paid_after_snapshot,

        COALESCE(
            paid_in_full_date < first_disbursement_date,
            FALSE
        ) AS flag_paid_before_disbursement,

        COALESCE(
            chargeoff_date < first_disbursement_date,
            FALSE
        ) AS flag_chargeoff_before_disbursement,

        COALESCE(
            loan_status = 'CHGOFF' AND chargeoff_date IS NULL,
            FALSE
        ) AS flag_chargeoff_without_date,

        COALESCE(
            loan_status = 'PIF' AND paid_in_full_date IS NULL,
            FALSE
        ) AS flag_paid_without_date,

        COALESCE(
            loan_status = 'CHGOFF'
            AND (
                gross_chargeoff_amount IS NULL
                OR gross_chargeoff_amount <= 0
            ),
            FALSE
        ) AS flag_chargeoff_without_positive_amount,

        COALESCE(
            term_months <= 0
            OR term_months <> FLOOR(term_months),
            TRUE
        ) AS flag_invalid_term,

        COALESCE(
            term_months > 360,
            FALSE
        ) AS flag_term_over_360_review,

        COALESCE(
            initial_interest_rate_pct <= 0
            OR initial_interest_rate_pct > 100,
            TRUE
        ) AS flag_invalid_rate,

        COALESCE(
            gross_approval <= 0
            OR guaranteed_approval < 0
            OR guaranteed_approval > gross_approval,
            TRUE
        ) AS flag_invalid_approval_amounts,

        COALESCE(
            gross_chargeoff_amount < 0,
            FALSE
        ) AS flag_negative_chargeoff_amount,

        COALESCE(
            first_disbursement_date >
                approval_date + INTERVAL '3 years',
            FALSE
        ) AS flag_long_disbursement_gap,

        paid_in_full_date IS NOT NULL
            AND chargeoff_date IS NOT NULL
            AS flag_both_event_dates,

        identical_record_count > 1
            AS flag_identical_public_record,

        COALESCE(
            REGEXP_FULL_MATCH(naics_code, '[0-9]{6}'),
            FALSE
        ) AS valid_naics_format

    FROM standardized
    CROSS JOIN run_config c
),

eligible AS (
    SELECT
        *,

        COALESCE(
            approval_date IS NOT NULL
            AND snapshot_date IS NOT NULL
            AND approval_date <= snapshot_date
            AND NOT flag_invalid_approval_amounts
            AND NOT flag_unknown_status,
            FALSE
        ) AS approval_reporting_eligible,

        COALESCE(
            funded_status
            AND approval_date IS NOT NULL
            AND snapshot_date IS NOT NULL
            AND approval_date <= snapshot_date
            AND NOT flag_invalid_approval_amounts
            AND NOT flag_missing_disbursement
            AND NOT flag_disbursement_before_approval
            AND NOT flag_disbursement_after_snapshot,
            FALSE
        ) AS funded_analysis_eligible

    FROM flagged
),

final AS (
    SELECT
        *,

        funded_analysis_eligible
            AND NOT flag_paid_before_disbursement
            AND NOT flag_chargeoff_before_disbursement
            AND NOT flag_chargeoff_after_snapshot
            AND NOT flag_paid_after_snapshot
            AND NOT flag_both_event_dates
            AND NOT flag_chargeoff_without_date
            AND NOT flag_paid_without_date
            AS credit_timing_eligible,

        funded_analysis_eligible
            AND NOT flag_invalid_rate
            AND NOT flag_invalid_term
            AND NOT flag_term_over_360_review
            AND COALESCE(rate_type IN ('F', 'V'), FALSE)
            AND COALESCE(revolver_indicator = 'N', FALSE)
            AND NOT flag_negative_chargeoff_amount
            AND NOT flag_chargeoff_without_positive_amount
            AND NOT flag_chargeoff_after_snapshot
            AND NOT flag_paid_after_snapshot
            AND NOT flag_paid_before_disbursement
            AND NOT flag_chargeoff_before_disbursement
            AND NOT flag_chargeoff_without_date
            AND NOT flag_paid_without_date
            AND NOT flag_both_event_dates
            AS financial_input_eligible

    FROM eligible
)

SELECT
    *,

    -- These describe observed events, not ready-to-use PD targets.
    -- Ineligible records return NULL, not a negative outcome label.

    CASE
        WHEN credit_timing_eligible
        THEN loan_status = 'CHGOFF'
    END AS chargeoff_observed_by_snapshot,

    CASE
        WHEN credit_timing_eligible
        THEN loan_status = 'PIF'
    END AS repayment_observed_by_snapshot

FROM final;


-- Recent approvals OR recent first disbursements.
-- Records matching both conditions are included once.

CREATE VIEW vw_sba_recent AS
SELECT *
FROM sba_clean
WHERE approved_in_window OR disbursed_in_window;


CREATE VIEW vw_approval_activity AS
SELECT *
FROM sba_clean
WHERE approved_in_window
    AND approval_reporting_eligible;


CREATE VIEW vw_recent_funded AS
SELECT *
FROM sba_clean
WHERE disbursed_in_window
    AND funded_analysis_eligible;


CREATE VIEW vw_credit_history AS
SELECT *
FROM sba_clean
WHERE credit_timing_eligible;


CREATE VIEW vw_recent_financial_inputs AS
SELECT *
FROM sba_clean
WHERE disbursed_in_window
    AND financial_input_eligible;
