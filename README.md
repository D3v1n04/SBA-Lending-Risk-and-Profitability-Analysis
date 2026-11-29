# SBA Lending Risk & Profitability Analysis

Python, DuckDB SQL, and Excel analysis of historical SBA 7(a) lending, paired with an illustrative 36-month equity cash-flow model.

## Business question

How does reallocating lending dollars from construction to healthcare change modeled three-year equity NPV under fixed loan and funding assumptions?

The comparison covers construction, healthcare, and transportation within the loans-up-to-$150,000 tier. It is an illustrative scenario analysis, not an optimized allocation or validated forecast.

## Dashboard

[View the dashboard PDF](excel/SBA_Lending_Dashboard.pdf)

The full Excel workbook is retained locally and excluded from Git because of its size.

## Results

The illustrative $10 million portfolio shifts $1.5 million from construction to healthcare:

- Construction: 40% to 25%.
- Healthcare: 30% to 45%.
- Transportation: unchanged at 30%.

| Historical risk vintage | Baseline equity NPV | Reallocated equity NPV | Modeled increase |
|---|---:|---:|---:|
| FY2023 | $180,630.40 | $188,874.85 | $8,244.45 |
| FY2022 | $216,089.70 | $218,256.60 | $2,166.90 |
| FY2021 | $209,669.00 | $223,569.05 | $13,900.05 |

All NPVs exclude recoveries arriving after month 36.

At 7% annual funding, FY2023 NPV per $100,000 lent becomes negative for both construction (-$798.01) and healthcare (-$279.51). Relative improvement does not guarantee positive NPV.

## Data and scope

- SBA FOIA 7(a) source files: 545,751 FY2010–FY2019 records and 403,644 FY2020–Present records.
- Recent reporting window: October 1, 2023 through September 30, 2026.
- Recent analytical export: 208,970 rows and 67 columns, covering approvals or first disbursements within the window.
- Approval-reporting eligible records also approved within the window: 204,450.
- Funded-analysis eligible records: 160,047.
- Financial-input eligible records: 119,895.
- Historical risk cohorts: term loans first disbursed in FY2021–FY2023, each observed for 36 months through the September 30, 2026 snapshot.
- Corrected monthly risk export: 10,584 rows and 45 columns.
- FRED DFF, DPRIME, and DGS10 provide historical rate context. Displayed scenarios use explicit fixed financing assumptions.

Generated datasets and the DuckDB database are excluded from Git.

## Methods

Python and DuckDB SQL support inspection, cleaning, eligibility flags, portfolio summaries, and monthly event diagnostics.

Industry-and-size monthly event rates are smoothed toward their corresponding size-tier vintage. Segment weights use beginning record counts and a smoothing constant of 200. This is a modeling convention, not an independently validated calibration.

Paid-in-full events more than 30 days before proxy maturity form the early-repayment proxy. Proxy maturity equals first disbursement plus reported term. Near- and after-maturity repayments remain separate.

Excel uses Power Query, PivotTables, XLOOKUP, amortization, delayed recoveries, debt funding, and discounted equity cash flows. Scenario results are saved as values for comparison.

## Base-case assumptions

| Input | Value |
|---|---:|
| Loan principal | $100,000 |
| Annual loan interest rate | 10% |
| Loan term | 120 months |
| Initial debt funding share | 80% |
| Annual funding rate | 5% |
| Annual required equity return | 12% |
| Annual servicing cost rate | 1% |
| Tax rate | 26% |
| Recovery delay | 6 months |
| Combined principal recovery share | 80% |
| Month-36 active-loan sale price | 100% of remaining active principal |

Payments stop in the modeled charge-off month. The missed-payment lead is fixed at zero and is not adjustable.

Separate sensitivities test 60% recovery, a 12-month recovery delay, and 7% funding.

## Validation performed

- Source and processed-population reconciliation.
- Unique monthly lookup keys and repayment-category reconciliation.
- Event-rate validity checks.
- Amortization and principal repayment checks.
- Debt continuity and cash-flow reconciliation.
- Independent Excel NPV calculation.
- Zero-event comparison against the no-loss model.
- Portfolio NPV change reconciled to the incremental reallocation calculation.

These checks establish specific numerical consistencies, not forecasting accuracy.

## Limitations

- Original-approval-weighted historical event rates are descriptive proxies, not outstanding-balance hazards.
- Public-status risk sets do not establish contractual performing populations.
- Charge-off dates do not identify when payments first stopped.
- Reported terms and rates may reflect modifications.
- The 30-day repayment band is a classification convention, not proof of contractual prepayment.
- Gross approval is not outstanding exposure; gross charge-off amounts are not lender loss given default.
- Recovery assumptions combine all sources once and do not imply automatic guarantee payment.
- Positive monthly profit is taxed without an immediate tax benefit for losses.
- Pending recoveries have no terminal value in the displayed NPV.
- Loan pricing and terms are held constant across industries.
- The allocation does not evaluate diversification, concentration limits, origination capacity, or implementation costs.

## Repository contents

- scripts/: preparation, diagnostics, and risk exports.
- sql/: transformations and analytical views.
- reports/: validation and diagnostic outputs.
- excel/SBA_Lending_Dashboard.pdf: dashboard export.
- requirements.txt: captured Python dependencies.

## Local setup and refresh

Use Python 3.13. Create and activate a virtual environment, then install requirements.txt.

Run scripts from the project root and review their arguments and dependencies before rebuilding.

export_excel_risk_inputs.py produces the older risk schema. After rebuilding that export, run scripts/fix_early_repayment_inputs.py to restore the corrected 45-column inputs before refreshing Excel.

Update Power Query source paths when moving the workbook. Keep credentials in a local .env file, excluded from Git.

The manually constructed Excel workbook is not automatically regenerated by the scripts.
