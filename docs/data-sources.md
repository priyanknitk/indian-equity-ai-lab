# Data sources and licensing

Candidate sources for research include public market-data endpoints, exchange-published data, and broker APIs. Availability, history depth, adjustment quality, rate limits, and redistribution rights differ.

Before adopting a provider, document:
- terms of service and redistribution rights
- symbol mapping and delisting coverage
- corporate-action adjustment methodology
- timestamp/timezone conventions
- missing-data behavior and rate limits
- whether historical index constituents are available

Do not commit downloaded market datasets unless redistribution is explicitly permitted. Prefer scripts and documented acquisition instructions over checked-in data.
