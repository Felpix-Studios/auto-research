# Identification Diagnostics — Python Track

Run the design-specific diagnostics referees expect to see *for the design being claimed*. Mandatory for any analysis with a causal interpretation.

Detect the design from the analysis goal and the model call:
- `PanelOLS(..., entity_effects=True, time_effects=True)` with treatment timing → **DiD / event study**
- `rdrobust` Python port → **RDD**
- `IV2SLS(...)` → **IV**
- `pysyncon` → **Synthetic control**
- Random assignment or experiment data → **RCT / OLS with exogenous treatment**
- `causalinference`, propensity-score weighting → **Matching / propensity score**

Ask once if ambiguous. Multiple designs → run all relevant blocks.

Save diagnostic figures to `output/diagnostics/` and numerical results to compact `.pkl` or `.parquet` files.

## Causal-Claim Gate

After running the relevant diagnostics, decide the strongest defensible claim:

- `causal` only if the design diagnostics support the identifying assumptions well enough for the claimed estimand.
- `descriptive` when the estimates are real and useful but identification assumptions are not credible.
- `exploratory` when diagnostics are mixed or fail but the exercise still informs feasibility or patterns.
- `proposal` when the available data cannot support interpretable estimates.

If diagnostics fail, first try a better supported estimand/specification using the verified data. If no credible causal design is supported, demote the framing instead of forcing the original causal claim.

Write `output/diagnostics/causal_credibility.json` with:

```json
{
  "claim_strength": "causal | descriptive | exploratory | proposal",
  "diagnostic_failures": ["..."],
  "recommended_framing": "...",
  "needs_new_data": false,
  "needs_new_analysis": false
}
```

The manuscript may use descriptive or exploratory real-data results, but must not describe them as clean causal evidence unless `claim_strength` is `causal`.

## DiD / event study

- Event-study coefficients with 95% CI from `linearmodels.PanelOLS` interaction terms — plot leads and lags
- Staggered timing: `differences::ATTgt` (Callaway-Sant'Anna port) or `pyfixest` Sun-Abraham; compare to the TWFE headline
- Manual Goodman-Bacon decomposition when TWFE is headline
- Placebo outcome / placebo period

## RDD

- `rdrobust` Python port: `rdrobust.rddensity(X, c=cutoff)` — report McCrary-type t and p
- `rdrobust.rdbwselect(...)` for bandwidth; re-estimate at 0.5×, 1×, 2×
- Donut-hole sensitivity
- Covariate balance at cutoff

## IV

- `linearmodels.IV2SLS(...).fit()` — first-stage F via `results.first_stage` / `results.diagnostics`
- Anderson-Rubin weak-IV-robust CI when F < 100 (manual or via `linearmodels` Wald tools)
- Over-identification: Sargan/Hansen J from the results object
- Reduced form alongside 2SLS

## Synthetic control

- `pysyncon` for in-space placebo permutation
- Pre-period RMSPE comparison
- In-time placebo
- Donor weights

## RCT / OLS with exogenous treatment

- Balance table per covariate (t-tests via `scipy.stats.ttest_ind` or `stargazer`)
- Randomization inference via `numpy.random.permutation` loop
- Attrition summary if relevant

## Matching

- Standardized mean differences pre/post via `causalinference` or manual computation
- Common support plot
- Sensitivity to caliper
