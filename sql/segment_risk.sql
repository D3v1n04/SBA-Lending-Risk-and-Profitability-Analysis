-- Compare outcomes within the same vintage, product and observation horizon.
-- Historical scope starts January 2018.
-- Each segmentation dimension is analyzed separately.

CREATE OR REPLACE VIEW vw_segment_risk AS

WITH horizons AS (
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
        AND first_disbursement_date >= DATE '2018-01-01'
),

segmented AS (
    SELECT
        h.*,
        d.dimension,
        d.segment

    FROM horizons h

    CROSS JOIN LATERAL (
        VALUES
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

    WHERE horizon_date <= snapshot_date
),

counts AS (
    SELECT
        dimension,
        segment,
        disbursement_quarter,
        revolver_indicator,
        horizon_months,

        COUNT(*) AS records,
        SUM(gross_approval) AS approval_dollars,

        COUNT(*) FILTER (
            WHERE loan_status = 'CHGOFF'
                AND chargeoff_date <= horizon_date
        ) AS chargeoffs,

        COUNT(*) FILTER (
            WHERE loan_status = 'PIF'
                AND paid_in_full_date <= horizon_date
        ) AS repayments

    FROM segmented

    GROUP BY
        dimension,
        segment,
        disbursement_quarter,
        revolver_indicator,
        horizon_months
),

proportions AS (
    SELECT
        *,
        chargeoffs::DOUBLE / records AS p
    FROM counts
)

SELECT
    * EXCLUDE (p),

    ROUND(
        100 * p,
        3
    ) AS chargeoff_pct,

    ROUND(
        100.0 * repayments / records,
        3
    ) AS repayment_pct,

    -- Illustrative 95% Wilson binomial intervals.
    -- These do not adjust for clustering or duplicated public records.

    ROUND(
        100 * (
            p
            + 3.8416 / (2 * records)
            - 1.96 * SQRT(
                p * (1 - p) / records
                + 3.8416 / (4.0 * records * records)
            )
        )
        / (1 + 3.8416 / records),
        3
    ) AS wilson_lower_pct,

    ROUND(
        100 * (
            p
            + 3.8416 / (2 * records)
            + 1.96 * SQRT(
                p * (1 - p) / records
                + 3.8416 / (4.0 * records * records)
            )
        )
        / (1 + 3.8416 / records),
        3
    ) AS wilson_upper_pct,

    -- Review thresholds, not guarantees of statistical reliability.
    records < 200 AS small_sample_flag,
    chargeoffs < 10 AS low_event_count_flag

FROM proportions;
