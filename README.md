# POS Web

Flask + PostgreSQL version of the PyQt5 POS system.

## Files
| Path | Purpose |
|---|---|
| `wsgi.py` | Entry point |
| `app/__init__.py` | App setup, CSRF, sessions, timeout, security headers |
| `app/routes.py` | Pages and API, each scoped to one business |
| `app/billing.py` | GST, loyalty and the invoice transaction |
| `app/documents.py` | PDF receipts, UPI QR, Excel tracker |
| `app/db.py`, `app/schema.sql` | Database access and tables |
| `app/templates`, `app/static` | Browser interface |
| `scripts/migrate.py`, `scripts/backup.sh` | SQLite import, PostgreSQL backup |

## Go online (Neon database + Render web service)
Do these in order. Keep your original `pos_data.db`, and never upload it to GitHub.

1. **Neon** (neon.com): create a project and copy its connection string.
2. **Import your data**, on your computer, inside this folder. Stop using the desktop app first,
   and use your latest `pos_data.db`.

       python -m venv .venv
       .venv\Scripts\activate                 (macOS/Linux: source .venv/bin/activate)
       pip install -r requirements.txt
       $env:DATABASE_URL="<Neon string>"      (macOS/Linux: export DATABASE_URL="<Neon string>")
       python scripts/migrate.py C:\path\to\pos_data.db

   It asks for a new `admin` password if the default is still in use, and prints the counts it verified.
   Run it before opening the website, or the first-run setup will create an empty store.
3. **GitHub**: create a *private* repository, then `git remote add origin <url>` and `git push -u origin main`.
4. **Render** (render.com): New > Blueprint > choose the repository. When asked for `DATABASE_URL`,
   paste the Neon string. The other settings come from `render.yaml`.
5. Open the `onrender.com` address Render shows, sign in, and make a test invoice.
   HTTPS is provided automatically.

**Own domain:** Render > service > Settings > Custom Domains, then add the DNS record it shows.

## Local run
Local development uses your own PostgreSQL and plain HTTP; production sets `APP_ENV=production`
(secure cookies, mandatory secret key and setup token) and runs under gunicorn.

    export DATABASE_URL=postgresql://localhost/pos     (leave APP_ENV unset)
    python wsgi.py                                     (http://127.0.0.1:5000)

## Tests
`TEST_DATABASE_URL` **is wiped**. Never point it at real data.

    pip install pytest
    TEST_DATABASE_URL=postgresql://localhost/pos_test LEGACY_DB=/path/to/copy.db python -m pytest tests

## Backups and monitoring
- `DATABASE_URL=... sh scripts/backup.sh` regularly; store copies off the computer.
- Restore into an empty database: `pg_restore --no-owner -d "$DATABASE_URL" backups/<file>.dump`
- Point an uptime monitor at `/healthz`; errors appear in Render's Logs.

## Free-tier limits (checked December 2026; verify before relying on them)
- Render free web service: sleeps after 15 idle minutes, about a minute to wake. Render advises against
  free instances for production. A paid instance (about $7/month) stays awake.
- Do **not** use Render's free PostgreSQL: it expires after 30 days.
- Neon free: 1 GB storage and 100 compute-hours a month per project.
