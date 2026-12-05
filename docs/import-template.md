# Listings import template (S2-M3-03)

Brokerages upload listings to `POST /api/v1/admin/listings/import`
as a multipart `file` field.

- File type: `.xlsx` (first sheet is read) or `.csv` (UTF-8, Excel's "CSV UTF-8" is fine)
- Max size: 5 MB. Max rows: 500.
- Empty template: [`data/import_template.xlsx`](../data/import_template.xlsx)
- The header row is the first row that contains `source_url`. Rows above it are ignored,
  so instruction rows on top are fine. Empty rows are skipped.
- Good rows are imported, bad rows are listed in `errors` with their row number.
  Uploading the same file again changes nothing.

## Columns

Required: the row is rejected if the cell is blank.

| Column | Example | Notes |
|---|---|---|
| `listing_id` | `MA-001` | Unique. Same id again = update that listing. |
| `source_url` | `https://...` | Where the price was published. |
| `collected_at` | `2026-11-24` | Date the data was collected. |
| `collected_by` | `Member 3` | Who collected it. |
| `area` | `Maadi` / `المعادي` | Must be a known area (English or Arabic): New Cairo, Sheikh Zayed, 6th of October, New Administrative Capital, Mostakbal City, North Coast – Ras El Hekma, Maadi. |
| `price_egp` | `3,948,000` | Total price in EGP. Commas are fine. |
| `area_sqm` | `84` | Unit size in m². |

Optional: leave blank if unknown. Blank is stored as unknown (null), never as 0.

| Column | Example | Notes |
|---|---|---|
| `verified_by` | `Member 1` | Who double-checked the row. |
| `developer` | `Example Developments` | |
| `delivery_date` | `2028-06-30`, `Q2 2028`, `2028` | A year means 31 Dec of that year; a quarter means its last day. Other text (e.g. "Delivered") is stored as unknown. |
| `down_payment_pct` | `10` | Percent, 0–100. A real 0 stays 0. |
| `years` | `8` | Installment years (whole number). |
| `frequency` | `monthly` | `monthly` or `quarterly`. |
| `delivery_payment_pct` | `10` | Percent, 0–100. |
| `maintenance_pct` | `8` | Percent. |
| `notes` | | Free text. |
| `title` | `2BR apartment` | |
| `unit_type` | `apartment` | |
| `bedrooms` | `2` | Whole number. |
| `image_urls` | `/listings/MA-001/1.webp;/listings/MA-001/2.webp` | Separated by `;`. |
| `image_credit` | | |

## Response

`ImportReport`:

```json
{"accepted": 1, "rejected": 2,
 "errors": ["row 3: area unknown ('Atlantis')", "row 4: price_egp missing"],
 "data_version": 7}
```

`data_version` goes up by 1 when the upload changed something. A wrong file type, a file over
5 MB, more than 500 rows, or no header row returns 400 in the standard error format.