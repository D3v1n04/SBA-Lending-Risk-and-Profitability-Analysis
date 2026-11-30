# SBA Lending Risk & Profitability Analysis

Python, DuckDB SQL, Excel, and Jupyter analysis of historical SBA 7(a) lending and illustrative 36-month equity cash flows.

The project examines whether reallocating lending from construction to healthcare improves modeled portfolio value—and when funding costs and other assumptions make the resulting portfolio economically unattractive.

## Key findings

- Shifting $1.5 million from construction to healthcare improves modeled NPV in all 15 tested vintage/scenario combinations.
- The reallocated portfolio has positive NPV in only six combinations: the base case and lower/slower recovery scenario across three vintages.
- FY2023 break-even annual funding rates are approximately 6.38% for construction, 6.78% for healthcare, and 6.05% for transportation.
- At 7% funding, reallocated portfolio NPV is negative across all three vintages despite improvements relative to the baseline allocation.

These are illustrative scenario results, not an optimized allocation, validated forecast, or evidence of statistical significance. Positive NPV means exceeding the assumed 12% required equity return.

## Explore the analysis

- [Excel dashboard PDF](excel/SBA_Lending_Dashboard.pdf)
- [Jupyter notebook](notebooks/allocation_robustness.ipynb)
- [Exported notebook results](reports/notebook_results/)
- [Python cash-flow model](scripts/sba_cashflow.py)

The full Excel workbook is retained locally and excluded from Git because of its size.

## Interactive Tableau dashboard

[Explore SBA Lending | Allocation & Funding Risk](https://public.tableau.com/app/profile/devin.lee1444/viz/SBALendingAllocationFundingRisk/SBALendingOverview)

Compare baseline and reallocated portfolio NPV by scenario, explore industry funding thresholds, and review outcomes across three historical vintages.

![SBA lending Tableau dashboard](images/tableau_dashboard.png)

### Pricing and funding sensitivity

![FY2023 pricing and funding sensitivity](reports/notebook_results/pricing_funding_sensitivity.png)

The black boundaries indicate zero equity NPV. Historical risk curves remain fixed when loan pricing and funding rates change.

### Portfolio stress comparison

![FY2023 portfolio stress comparison](reports/notebook_results/portfolio_stress_comparison.png)

Reallocation can improve relative value while the resulting portfolio still has negative NPV.

## Business question and allocation

How does reallocating lending dollars from construction to healthcare change modeled three-year equity NPV, and under which assumptions does the lending strategy meet the required equity return?

The comparison covers construction, healthcare, and transportation within the loans-up-to-$150,000 tier.

The illustrative $10 million portfolio shifts $1.5 million:

| Industry | Baseline share | Reallocated share |
|---|---:|---:|
| Construction | 40% | 25% |
| Healthcare | 30% | 45% |
| Transportation | 30% | 30% |

## Excel scenario results

| Historical risk vintage | Baseline equity NPV | Reallocated equity NPV | Modeled increase |
|---|---:|---:|---:|
| FY2023 | $180,630.40 | $188,874.85 | $8,244.45 |
| FY2022 | $216,089.70 | $218,256.60 | $2,166.90 |
| FY2021 | $209,669.00 | $223,569.05 | $13,900.05 |

These saved Excel comparisons use loan NPVs rounded to cents. The notebook retains full precision, producing small documented differences when scaling to portfolio dollars.

All displayed NPVs exclude recoveries arriving after month 36.

## Notebook analysis

One notebook combines input validation, model reconciliation, historical evidence review, economic thresholds, sensitivity analysis, and combined stresses.

### Reconciliation and evidence

Python reproduces all nine saved Excel industry/vintage loan NPVs to the cent and the $3,282.94 no-event benchmark. Allocation changes reconcile when calculated using the rounded Excel loan inputs.

The evidence review compares cohort sizes, charge-off and early-repayment counts, smoothing weights, and monthly charge-off adjustments. FY2021 healthcare has only 11 charge-offs, illustrating why passing a review threshold does not establish high confidence.

### Break-even funding rates

Annual funding rates producing zero modeled equity NPV, with the loan rate fixed at 10%:

| Historical risk vintage | Construction | Healthcare | Transportation |
|---|---:|---:|---:|
| FY2021 | 6.2386% | 6.9347% | 7.0735% |
| FY2022 | 6.6664% | 6.7650% | 6.7703% |
| FY2023 | 6.3782% | 6.7848% | 6.0498% |

These thresholds depend on the remaining base-case assumptions and represent economic break-even at a 12% required equity return, not zero accounting profit.

The pricing sensitivity evaluates illustrative annual loan rates of 8%–14% and funding rates of 3%–9%. These ranges are testing assumptions, not market estimates.

### Combined stresses

Each scenario is evaluated across FY2021–FY2023 using the same assumptions for all three industries.

| Scenario | Funding rate | Recovery share | Recovery delay | Active-loan sale price |
|---|---:|---:|---:|---:|
| Base case | 5% | 80% | 6 months | 100% |
| Higher funding only | 7% | 80% | 6 months | 100% |
| Lower and slower recovery | 5% | 60% | 12 months | 100% |
| Combined stress | 6% | 60% | 12 months | 95% |
| Stronger combined stress | 7% | 60% | 12 months | 90% |

Sale prices are percentages of remaining active principal.

| Scenario | Vintages with improved NPV | Vintages with positive reallocated NPV |
|---|---:|---:|
| Base case | 3 of 3 | 3 of 3 |
| Higher funding only | 3 of 3 | 0 of 3 |
| Lower and slower recovery | 3 of 3 | 3 of 3 |
| Combined stress | 3 of 3 | 0 of 3 |
| Stronger combined stress | 3 of 3 | 0 of 3 |

The analysis supports further consideration of the industry shift under base assumptions. It also shows that reallocation alone does not resolve unfavorable funding and exit economics.

Scenario counts are not probabilities or independent statistical trials. The stresses are not calibrated recession scenarios.

## Data and scope

- SBA FOIA 7(a) source files: 545,751 FY2010–FY2019 records and 403,644 FY2020–Present records.
- Recent reporting window: October 1, 2023 through September 30, 2026.
- Recent analytical export: 208,970 rows and 67 columns, covering approvals or first disbursements within the window.
- Approval-reporting eligible records also approved within the window: 204,450.
- Funded-analysis eligible records: 160,047.
- Financial-input eligible records: 119,895.
- Historical risk cohorts: term loans first disbursed in FY2021–FY2023, each observed for 36 months through the September 30, 2026 snapshot.
- Corrected monthly risk export: 10,584 rows and 45 columns, using the `monthly_smoothed_v3` schema.
- Notebook comparison: nine industry/vintage groups containing 324 monthly risk-input rows.
- FRED DFF, DPRIME, and DGS10 provide historical rate context. Displayed scenarios use explicit fixed financing assumptions.

Generated datasets and the DuckDB database are excluded from Git.

## Methods

Python and DuckDB SQL support inspection, cleaning, eligibility flags, portfolio summaries, and monthly event diagnostics.

Industry-and-size monthly event rates are smoothed toward their corresponding size-tier vintage. Segment weights use beginning record counts and a smoothing constant of 200. The benchmark includes the target industry. This is a modeling convention, not an independently validated calibration.

Paid-in-full events more than 30 days before proxy maturity form the early-repayment proxy. Proxy maturity equals first disbursement plus reported term. Near- and after-maturity repayments remain separate.

Excel uses Power Query, PivotTables, XLOOKUP, amortization, delayed recoveries, debt funding, and discounted equity cash flows. Scenario comparisons are saved as values.

The reusable Python model reproduces the workbook conventions:

- Charge-offs occur before scheduled monthly payments.
- Early repayments occur after scheduled payments.
- Recoveries arrive after the assumed delay and contribute to debt repayment.
- Remaining active loans are sold at the horizon.
- All remaining debt is repaid at the horizon.
- Positive monthly pretax profit is taxed without an immediate loss benefit.
- Pending recoveries have no terminal cash value.

The notebook uses a numerical bisection search for break-even funding rates and retains full precision throughout subsequent calculations.

## Base-case assumptions

| Input | Value |
|---|---:|
| Loan principal | $100,000 |
| Annual loan interest rate | 10% |
| Loan term | 120 months |
| Model horizon | 36 months |
| Initial debt funding share | 80% |
| Annual funding rate | 5% |
| Annual required equity return | 12% |
| Annual servicing cost rate | 1% |
| Tax rate | 26% |
| Recovery delay | 6 months |
| Combined principal recovery share | 80% |
| Month-36 active-loan sale price | 100% of remaining active principal |

Payments stop in the modeled charge-off month. The missed-payment lead is fixed at zero and is not adjustable.

## Validation performed

- Source and processed-population reconciliation.
- Unique monthly lookup keys and repayment-category reconciliation.
- Complete 36-month coverage for the nine selected risk curves.
- Event-rate validity checks.
- Amortization and principal repayment checks.
- Debt continuity and cash-flow reconciliation.
- Independent Excel NPV calculation.
- Python-to-Excel reconciliation for nine loan NPVs.
- Zero-event comparison against the no-loss model.
- Portfolio NPV changes reconciled to incremental reallocation calculations.
- Numerical zero-NPV residual checks at funding break-even rates.
- Notebook execution from a restarted kernel.

These checks establish specific numerical consistencies, not forecasting accuracy.

## Limitations

- Original-approval-weighted historical event rates are descriptive proxies, not calibrated outstanding-balance hazards.
- Public-status risk sets do not establish contractual performing populations.
- Charge-off dates do not identify when payments first stopped.
- Reported terms and rates may reflect modifications.
- The 30-day repayment band is a classification convention, not proof of contractual prepayment.
- Gross approval is not outstanding exposure; gross charge-off amounts are not lender loss given default.
- Recovery assumptions combine all sources once and do not imply automatic guarantee payment.
- Positive monthly profit is taxed without an immediate tax benefit for losses.
- Pending recoveries have no terminal value in the displayed NPV.
- Loan pricing and terms are held constant across industries within each scenario.
- Pricing changes do not alter borrower selection, charge-off, or early-repayment inputs.
- Smoothing strength is assumed, and clearing review thresholds does not establish statistical confidence.
- The allocation does not evaluate diversification, concentration limits, origination capacity, or implementation costs.

## Repository contents

| Path | Contents |
|---|---|
| `scripts/` | Preparation, diagnostics, risk exports, and reusable cash-flow model |
| `sql/` | Transformations and analytical views |
| `notebooks/allocation_robustness.ipynb` | Economic thresholds and allocation robustness analysis |
| `reports/` | Validation and diagnostic outputs |
| `reports/notebook_results/` | Reconciliation tables, evidence review, thresholds, sensitivities, stress results, and charts |
| `excel/SBA_Lending_Dashboard.pdf` | Excel dashboard export |
| `requirements.txt` | Captured Python dependencies |

## Local setup and refresh

Use Python 3.13. From the project root:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

In VS Code, open `notebooks/allocation_robustness.ipynb`, select the project `.venv` kernel, and run all cells in order.

The notebook requires the corrected local file:

```text
data/processed/sba_risk_assumptions.csv
```

It checks for `monthly_smoothed_v3` before modeling. Tables and charts are saved to `reports/notebook_results/`.

Run preparation scripts from the project root and review their arguments and dependencies before rebuilding.

`export_excel_risk_inputs.py` produces the older risk schema. After rebuilding that export, run `scripts/fix_early_repayment_inputs.py` to restore the corrected 45-column inputs before refreshing Excel or running the notebook. The correction script expects V2 input; do not rerun it against an already corrected V3 file.

Update Power Query source paths when moving the workbook. Keep credentials in a local `.env` file, excluded from Git.

The manually constructed Excel workbook is not automatically regenerated by the scripts.
