# EXP-001 — Momentum + Volume

**Status:** Design / data foundation.

Investigate whether recent price momentum plus unusual trading volume is associated with subsequent 5-session relative outperformance in Indian equities.

## Initial protocol
- Daily NSE equity data.
- Initial 10-symbol sample is for pipeline development only.
- Target universe: Nifty 100, subject to obtaining defensible historical constituent membership.
- Features: 5D/20D/60D momentum, 20D relative volume, 14D RSI, 20D volatility, distance from 20D SMA, and Nifty 50 market return.
- Signal after close; hypothetical entry next session open.
- Compare momentum-only and momentum-plus-volume variants.
- Evaluate chronologically and account for costs.

No performance claims are made until the experiment is implemented and evaluated.
