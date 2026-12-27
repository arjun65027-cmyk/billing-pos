# Project status

**Deployment: NOT DONE.** No GitHub or hosting account was available. No public URL exists.

## Important
The desktop `modules/` source was never provided. This is a rebuild from `main.py`, the README,
the database schema and its records, not a line-by-line port.

## Inferred rules (confirm against the desktop app)
- Invoice number: `INV-` + 6 digits, continuing the stored counter (matches data).
- Loyalty earn: 1 point per Rs.10 of the bill total, rounded down (matches data). Editable.
- Loyalty redeem: 1 point = Rs.1 off (no evidence in data). Editable.
- Prices exclude GST (all sales so far are 0%, so unproven). Setting available.
- Discount applies before GST, spread across items. CGST/SGST rounded per item.
- `line_total` is price x quantity, before discount and tax.
- Admin sees everything; cashier bills, adds customers and sees only their own invoices.

## Completed
Setup, login/logout, roles, idle timeout, users, products, stock and movement log, customers,
loyalty, billing, GST, invoice history, print, PDF (3 templates), dashboard, reports, Excel export,
UPI QR, business isolation, migration, backup script.

## Not ported / different
- Pine Labs Plutus: the SDK runs on the shop PC, which a cloud server cannot reach. Card is recorded manually.
- ESC/POS thermal printing: use the browser print dialog. 58 mm PDF is the Minimal template.
- Twilio settings exist in the old database; behaviour unknown, not ported, secrets not copied.
- Camera scanning needs a browser with BarcodeDetector. USB scanners and manual entry work.
- Excel tracker is downloaded on demand instead of updated on disk.
- IGST / inter-state sales: not implemented.
- PDF uses "Rs." and Latin fonts only (no Tamil or rupee glyph).

## Testing
5 automated tests pass on PostgreSQL 16; browser check of scan-to-invoice and mobile widths.
The build sandbox had no `psycopg`, `bcrypt` or `gunicorn`: tests used small local stand-ins for the
first two. **Re-run the tests with the real packages before going live.**
Not tested: gunicorn, `backup.sh` restore, Neon/Render, camera, physical scanner or printer.

## Known issues / verify
- Stored GSTIN is a placeholder starting `29` (Karnataka); the address is Avadi (Tamil Nadu, `33`).
- Old database has 12% and 28% GST slabs, kept as they were. Confirm each product's current rate.
- The only product, atta, is set to 0%. Confirm that rate.
- Login throttling is per server process.

## Resume
Follow "Go online" in README.md. First real check: `python -m pytest tests` with `TEST_DATABASE_URL`.
