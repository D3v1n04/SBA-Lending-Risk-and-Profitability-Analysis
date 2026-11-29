-- Historical estimation window:
-- October 2020 through September 2023.
-- Keep annual disbursement vintages separate.
-- Require a complete potential 36-month observation period.

CREATE OR REPLACE VIEW vw_risk_population AS
SELECT
    a.*,

    YEAR(
        first_disbursement_date + INTERVAL '3 months'
    )::INTEGER AS disbursement_fiscal_year

FROM vw_sba_analysis a
CROSS JOIN risk_config r

WHERE credit_timing_eligible
    AND first_disbursement_date
        BETWEEN r.risk_start AND r.risk_end

    AND first_disbursement_date
        + INTERVAL '36 months' <= snapshot_date;


CREATE OR REPLACE VIEW vw_risk_assumptions AS

WITH expanded AS (
    SELECT
        p.*,
        h.months AS horizon_months,

        CAST(
            first_disbursement_date
                + h.months * INTERVAL '1 month'
            AS DATE
        ) AS horizon_date,

        d.dimension,
        d.segment

    FROM vw_risk_population p

    CROSS JOIN (
        VALUES (12), (24), (36)
    ) h(months)

    CROSS JOIN LATERAL (
        VALUES
            ('Portfolio', 'All'),
            ('Industry', industry_sector),
            ('Loan size', loan_size_tier),
            ('Business stage', business_stage),
            (
                'Lender',
                COALESCE(
                    lender_location_id,
                    bank_name,
                    'Unknown'
                )
            )
    ) d(dimension, segment)
),

counts AS (
    SELECT
        dimension,
        segment,
        disbursement_fiscal_year,
        revolver_indicator,
        horizon_months,

        COUNT(*) AS sample_records,
        SUM(gross_approval) AS original_approval_dollars,

        COUNT(*) FILTER (
            WHERE loan_status = 'CHGOFF'
                AND chargeoff_date <= horizon_date
        ) AS chargeoff_records,

        COUNT(*) FILTER (
            WHERE loan_status = 'PIF'
                AND paid_in_full_date <= horizon_date
        ) AS repaid_records

    FROM expanded

    GROUP BY
        dimension,
        segment,
        disbursement_fiscal_year,
        revolver_indicator,
        horizon_months
),

rates AS (
    SELECT
        *,
        chargeoff_records::DOUBLE / sample_records AS p
    FROM counts
)

SELECT
    dimension || '|'
        || segment || '|'
        || disbursement_fiscal_year::VARCHAR || '|'
        || revolver_indicator || '|'
        || horizon_months::VARCHAR
        AS risk_lookup_key,

    * EXCLUDE (p),

    p AS observed_chargeoff_fraction,

    repaid_records::DOUBLE / sample_records
        AS observed_repayment_fraction,

    -- Illustrative 95% Wilson binomial intervals.
    -- Clamp numerical rounding at the theoretical 0/1 bounds.

    GREATEST(
        0.0,
        (
            p
            + 3.8416 / (2 * sample_records)
            - 1.96 * SQRT(
                p * (1 - p) / sample_records
                + 3.8416
                    / (4.0 * sample_records * sample_records)
            )
        ) / (1 + 3.8416 / sample_records)
    ) AS wilson_lower_fraction,

    LEAST(
        1.0,
        (
            p
            + 3.8416 / (2 * sample_records)
            + 1.96 * SQRT(
                p * (1 - p) / sample_records
                + 3.8416
                    / (4.0 * sample_records * sample_records)
            )
        ) / (1 + 3.8416 / sample_records)
    ) AS wilson_upper_fraction,

    sample_records < 200 AS small_sample_review,
    chargeoff_records < 10 AS low_event_count_review,

    'Portfolio|All|'
        || disbursement_fiscal_year::VARCHAR || '|'
        || revolver_indicator || '|'
        || horizon_months::VARCHAR
        AS portfolio_reference_key

FROM rates;
