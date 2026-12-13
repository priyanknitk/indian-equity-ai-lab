# Research methodology

## EXP-001: Momentum + Volume

Hypothesis: among the defined NSE equity universe, recent momentum combined with unusually high volume may be associated with higher subsequent relative returns over 5 sessions.

The runnable baseline, rules and reproduction commands are maintained in
[EXP-001](../experiments/exp_001_momentum_volume/README.md).

### Timing discipline
- Compute features only from information available by the signal timestamp.
- A signal formed after session close cannot fill at that same close unless a realistic closing-auction model is explicitly implemented.
- Initial execution assumption: next session open, with costs and slippage.
- Prevent overlapping label leakage across chronological partitions using purging/embargo where appropriate.

### Bias controls
- Track historical index membership to address survivorship bias.
- Adjust for splits and dividends consistently.
- Record delistings and unavailable symbols rather than silently dropping them.
- Avoid tuning on the final test period.

### Reporting
Report gross and net returns, benchmark-relative returns, CAGR, volatility, Sharpe, maximum drawdown, turnover, hit rate, trade count, and sensitivity across market regimes. Disclose all assumptions.
