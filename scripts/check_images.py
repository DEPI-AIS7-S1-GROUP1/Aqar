"""Check the listing photos referenced in the listings sheet.

Usage (from the repo root):
    python scripts/check_images.py path/to/listings.xlsx
    python scripts/check_images.py path/to/listings.xlsx --public frontend/public

For every row in the 'raw' sheet it checks that each path in image_urls
(for example /listings/SZ-001/1.webp) exists under the public folder,
is a .webp file and is smaller than 200 KB. It also lists units that have
no photos (that is allowed, the frontend shows a placeholder).
Exit code 1 if any problem was found, 0 otherwise.
"""
import argparse
import os
import sys

import openpyxl

MAX_BYTES = 200 * 1024


def find_header_row(sheet):
    """Return (row_number, {column_name: column_index}) for the header row."""
    for row in sheet.iter_rows(min_row=1, max_row=30):
        if row[0].value == "source_url":
            columns = {cell.value: index for index, cell in enumerate(row) if cell.value}
            return row[0].row, columns
    raise ValueError("Header row starting with 'source_url' not found")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sheet", help="Path to the listings .xlsx file")
    parser.add_argument("--public", default="frontend/public", help="Folder that holds /listings/...")
    args = parser.parse_args()

    workbook = openpyxl.load_workbook(args.sheet, read_only=True)
    sheet = workbook["raw"]
    header_row, columns = find_header_row(sheet)

    problems = []
    without_photos = []
    checked_files = 0

    for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
        listing_id = row[columns["listing_id"]]
        if not listing_id:
            continue  # example or empty row

        image_urls = row[columns["image_urls"]]
        if not image_urls:
            without_photos.append(listing_id)
            continue

        for url in str(image_urls).split(";"):
            url = url.strip()
            if not url:
                continue
            path = os.path.join(args.public, url.lstrip("/"))
            checked_files += 1
            if not url.endswith(".webp"):
                problems.append(f"{listing_id}: not a .webp file: {url}")
            if not os.path.isfile(path):
                problems.append(f"{listing_id}: file not found: {path}")
            elif os.path.getsize(path) >= MAX_BYTES:
                size_kb = os.path.getsize(path) // 1024
                problems.append(f"{listing_id}: file is {size_kb} KB (limit 200 KB): {path}")

    print(f"Checked {checked_files} image files.")
    print(f"Units without photos ({len(without_photos)}): {', '.join(without_photos) or 'none'}")

    if problems:
        print(f"\n{len(problems)} problem(s):")
        for problem in problems:
            print(" -", problem)
        sys.exit(1)

    print("All image paths are OK.")


if __name__ == "__main__":
    main()
