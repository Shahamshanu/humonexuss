# HUMONEXUS Project Context

- **Stack**: Python 3.14 (`.venv\Scripts\python.exe`), Flask, Flask-SQLAlchemy, Flask-Login, Werkzeug security.
- **Entrypoint**: `app.py` (models, RBAC `@role_required`, REST APIs, auto-seeding, runs on `0.0.0.0:5000`).
- **Frontend**: `templates/index.html` (single-page UI).
- **Database**: Defaults to SQLite (`humonexus.db`) with automatic fallback to `DATABASE_URL` for PostgreSQL (`postgres://` normalized to `postgresql://`).
- **Tables**: `User`, `Hospital`, `BloodInventory`, `EmergencySOS`, `OrganRegistry`, `AuditLog`.
- **Emergency Access Policy**:
  - Patients do **not** log in during emergencies: `GET /api/dashboard-data` (hospital contacts, blood stock, eligible donors, transplant centers) and `POST /api/sos` (Emergency Blood SOS broadcast) are open without authentication.
  - Bikers/Donors (`patient@humonexus.in` / `user123`), Nurses (`nurse@humonexus.in` / `nurse123`), Doctors (`doctor@humonexus.in` / `doc123`), and Admins (`admin@humonexus.in` / `admin123`) log in for role-protected actions (`POST /api/organ-pledge`, `/api/nurse/*`, `/api/doctor/*`, `/api/admin/*`).
- **Run Command**: `.\.venv\Scripts\python.exe app.py`
- **GitHub Sync Policy**:
  - Whenever you make code or template changes in this workspace and `git` + `origin` remote are configured, commit the changes with a clear message and push to `origin main` (or run `.\sync-github.ps1 "<commit message>"`) so GitHub stays in sync.
  - Keep `.venv/`, `.env`, and `*.db` excluded via `.gitignore` (since the repo is public and `app.py` auto-creates/seeds `humonexus.db`).
