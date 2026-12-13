# Importing NSE corporate actions

## Download the source file

Use the NSE [Corporate Filings - Actions](https://www.nseindia.in/companies-listing/corporate-filings-actions) page and select the Equity/SME corporate-actions table, date range, then **Download (.csv)**. NSE's data portal also exposes a Corporate Actions calendar with an **Export CSV** control: https://data.nseindia.com/corporate-actions.

The visible NSE table fields include Symbol, Company Name, Series, Purpose, Face Value, Ex-Date, Record Date, and book-closure dates. The importer accepts those headers case-insensitively, including common punctuation variations. It also accepts Excel serial dates seen in older exports.

## Run the importer

```bash
ieal import-nse-corporate-actions \
  --input path/to/nse-corporate-actions.csv \
  --output data/reference/corporate_actions.csv
```

The output is the project's canonical corporate-action CSV and can be loaded with `read_corporate_actions_csv`. The original downloaded file should be retained separately with its retrieval date; the normalized rows record the retrieval date and NSE source URL. The exchange `Series` value is retained and should be used with symbol and ex-date for exact-day identity resolution.

## Purpose parsing policy

- `BONUS a:b`: interpreted as `1 + a/b` post-action shares per old share. For example, BONUS 2:5 becomes 1.4.
- Face-value split/sub-division with explicit old and new face values: share ratio is old face value divided by new face value.
- Dividend: cash amount is extracted when expressed as Rs/Re per share.
- Rights, buybacks, and interest payments are classified separately but are not price-adjusted. NSE buyback labels with or without spaces/hyphens are recognized.
- Unrecognized or ambiguous purpose strings are retained as `other`; the original Purpose text is preserved.

Rows without a symbol or ex-date are skipped and reported. Duplicate normalized event IDs are counted and emitted once. This is an import adapter, not a completeness guarantee: inspect warnings and compare record counts with the source export after every import. The exchange export does not expose ISIN in the displayed table, so these events remain symbol-keyed until joined to a separately verified, date-aware security master.

## Important limitation

The export schema is based on the columns displayed by NSE's current corporate-actions page. The repository does not automate browser downloads or call undocumented NSE JSON endpoints. If NSE changes the export headers or date conventions, the adapter fails with a clear schema/date error rather than silently guessing.
