# Automated Database Backup & Disaster Recovery System

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%2F18-4169E1?logo=postgresql&logoColor=white)
![AWS S3](https://img.shields.io/badge/AWS%20S3-Boto3-FF9900?logo=amazons3&logoColor=white)
![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

An end-to-end **PostgreSQL Backup, Cloud Replication, Integrity Verification, Anomaly Monitoring, and Isolated Disaster Recovery Platform** built with Python, FastAPI, APScheduler, Boto3, SQLAlchemy, React, and Docker.

> **Why this project exists:** Manual backups fail silently, local-only backups are lost during host failures, checksums alone do not prove a backup is restorable, and unguarded restores can overwrite live production data. This platform automates the complete backup-verify-replicate-recover lifecycle with RPO/RTO tracking and safety guardrails.

---

## Table of Contents

1. [Screenshots](#screenshots)
2. [Core Features](#1-core-features)
3. [System Architecture & Data Flow](#2-system-architecture--data-flow)
4. [Technology Stack](#3-technology-stack)
5. [Database Metadata Schema](#4-database-metadata-schema)
6. [REST API Reference](#5-rest-api-reference)
7. [Project Structure](#6-project-structure)
8. [Quick Start (Local Setup)](#7-quick-start-local-setup)
9. [Running with Docker](#8-running-with-docker)
10. [AWS S3 & Encryption Setup](#9-aws-s3--encryption-setup)
11. [Configuration Reference (.env)](#10-configuration-reference-env)
12. [Testing & Verification](#11-testing--verification)
13. [Security & RPO/RTO Design](#12-security--rporto-design)
14. [Interview Quick-Reference](#13-interview-quick-reference)
15. [Future Enhancements](#14-future-enhancements)

---

## Screenshots

### Backup Monitoring & Verification Dashboard
![Backup Monitoring Dashboard](docs/screenshots/dashboard-backups.png)

### Isolated Recovery Console & RTO Tracking
![Recovery Console](docs/screenshots/recovery-console.png)

### Point-in-Time Recovery (PITR) & WAL Archiving Planner
![PITR & WAL Planner](docs/screenshots/pitr-planner.png)

---

## 1. Core Features

### Automated & Multi-Database Backups
- Creates compressed custom-format PostgreSQL backups (`.dump`) using `pg_dump -F c`.
- Supports backing up any non-template database on the connected PostgreSQL server (auto-listed via `GET /api/databases`).
- Organizes artifacts into tier directories (`backups/hourly/`, `daily/`, `weekly/`, `monthly/`, `manual/`) with timestamped filenames and records duration, file size, and SHA-256 digest.
- Optional **Fernet symmetric encryption** (`.dump.enc`) using `cryptography`.

### Configurable Scheduling & Safe Retention
- Managed by **APScheduler** (`BackgroundScheduler`) supporting `interval:` (e.g., `interval:60m`) and 5-field `cron:` (e.g., `cron:0 2 * * *`) expressions persisted in the metadata database.
- Enforces configurable tier retention limits (defaults: **24 hourly, 7 daily, 4 weekly, 12 monthly**).
- **Safety guard:** Before pruning expired local and cloud copies, verifies that at least `MIN_REQUIRED_BACKUPS` valid recovery points remain.

### Off-Site Cloud Replication (AWS S3 + Local Mirror)
- **AWS S3 (`s3` mode):** Uploads via `boto3` using IAM roles or standard AWS credential chains (never hard-coded keys), configures `AES256` or `aws:kms` server-side encryption, verifies `ContentLength` and `sha256` metadata via `head_object`, and supports bucket versioning + Glacier lifecycle tiering.
- **Local Cloud Simulator (`local_mock` mode):** Mirrors S3 object + metadata storage locally under `backups/_s3_mirror/` so all upload, verification, retry, and deletion workflows run without an AWS account.
- **Resilience Retries:** Exponential backoff retries (`S3_MAX_RETRIES`) plus an optional `simulate_cloud_failure` flag for resilience testing.

### Multi-Layer Integrity Verification & Anomaly Detection
- **SHA-256 Checksum:** Computed at creation and re-verified on demand or before every restore to detect tampering or bit-rot.
- **Structural Archive Check:** Decrypts (if encrypted, into an isolated temp directory) and validates `PGDMP` headers and table-of-contents entries using `pg_restore --list`.
- **Cloud Sync Check:** Confirms off-site S3 object existence, byte size, and SHA-256 consistency.
- **Anomaly Detection (`backend/anomaly.py`):** Compares successful backups against historical baselines (size ratio / 3-sigma, duration spikes, and consecutive failure streaks) and raises observational warning alerts without ever auto-deleting backups.

### Safe Recovery Engine & RTO Measurement
- Pre-flight check validates status, downloads from cloud if the local file is missing, and verifies SHA-256 + archive TOC before invoking `pg_restore`.
- **Isolated-by-Default Guard:** Restores default to `RESTORE_TEST_DB` (`company_db_restore_test`). Direct overwrite of the primary database (`PG_DATABASE`) is **rejected** and logged in `AuditLog` unless both `allow_production_overwrite=true` and a valid `ADMIN_AUTH_TOKEN` are supplied.
- Verifies restored public tables and row counts via `psycopg2` and records exact recovery duration (**RTO** in seconds).

### Point-in-Time Recovery (PITR) Helper
- Inspects live PostgreSQL `archive_mode`, `wal_level`, archived WAL segments, and base backups.
- Triggers physical base backups via `pg_basebackup`.
- Generates ready-to-use `postgresql.conf` WAL archiving rules and `recovery.signal` / `postgresql.auto.conf` snippets for any target ISO-8601 timestamp.

### Monitoring Dashboard, Alerts & Secret-Redacting Logs
- **FastAPI REST API** with OpenAPI/Swagger UI at `/docs`.
- **React + Vite Dashboard** featuring KPI metrics (Backups, Success/Failure, Local & Cloud Storage, Measured RPO & RTO vs SLA targets), Backup History actions, Recovery Console, Schedule/Retention editor, PITR Planner, Alerts/Audit/Logs viewer, and 4 switchable themes (`Solar Gold`, `Neon Sakura`, `Cobalt Lime`, `Emerald`).
- **Secret Redaction:** Rotating file logs (`logs/backup_logs.log`) and error messages scrub database passwords, encryption keys, and tokens (`***REDACTED***`). Optional webhook alert delivery via `ALERT_WEBHOOK_URL`.

---

## 2. System Architecture & Data Flow

```text
+-------------------------------------------------------------------+
|                   React Monitoring Dashboard                      |
|     KPIs (RPO/RTO) | Backups | Recovery | Schedules | PITR | Logs |
+---------------------------------+---------------------------------+
                                  | HTTP / JSON (/api/*)
                                  v
+-------------------------------------------------------------------+
|                       FastAPI Control Plane                       |
|   REST API (main.py)  |  APScheduler (scheduler.py)  |  Auth/Audit|
+---+---------------+-------------------+------------------+--------+
    |               |                   |                  |
    v               v                   v                  v
[Backup Engine] [Verification]   [Recovery Engine]   [Metadata DB]
 pg_dump -F c    SHA-256 +        Pre-flight check    SQLite / PG
 Fernet (.enc)   pg_restore       Isolated DB first   (SQLAlchemy)
                 --list           pg_restore + verify
    |                                   ^
    v                                   |
[Local Storage]  <--->  [Cloud Storage (AWS S3 / Local Mirror)]
 backups/daily|weekly    boto3 + SSE (AES256/KMS) + Retry Backoff
```

---

## 3. Technology Stack

| Category | Technology | Purpose |
| --- | --- | --- |
| **Language** | Python 3.11+ | Automation engines, API, scheduling, verification |
| **Web API** | FastAPI + Uvicorn + Pydantic | REST endpoints, validation, OpenAPI docs |
| **Database** | PostgreSQL (`pg_dump`, `pg_restore`, `pg_basebackup`), `psycopg2-binary` | Primary target DBs & physical/logical backup utilities |
| **ORM / Metadata** | SQLAlchemy 2.x (SQLite default, PostgreSQL supported) | Persistent backup, verification, recovery, schedule & audit records |
| **Scheduler** | APScheduler | Configurable hourly/daily/weekly/monthly cron & interval jobs |
| **Cloud Storage** | Boto3 (Amazon S3) | Off-site backup replication, versioning, lifecycle, KMS encryption |
| **Security** | `cryptography` (Fernet), SHA-256, Secret Redaction | At-rest backup encryption, integrity hashing, log sanitization |
| **Frontend** | React 18, Vite 5, Lucide Icons | Interactive monitoring & recovery web console |
| **Containers & Tests** | Docker, Docker Compose, Pytest, HTTPX | Containerized deployment and automated test suite |

---

## 4. Database Metadata Schema

Control-plane state is persisted in `database/models.py`:

| Model / Table | Description |
| --- | --- |
| `BackupRecord` (`backup_records`) | Backup ID, DB name, category, file path, size, SHA-256, duration, encryption flag, S3 bucket/key/ETag/version, verification status, anomaly flags |
| `VerificationRecord` (`verification_records`) | History of `checksum`, `archive_list`, `cloud_sync` checks linked to each backup |
| `RecoveryRecord` (`recovery_records`) | Recovery ID, source backup, target DB, isolated vs production flag, status (`success`/`rejected`/`failed`), RTO duration, verified tables/rows |
| `ScheduleConfig` (`schedule_configs`) | Enabled state, `cron_or_interval` trigger, `retention_count`, cloud/verify toggles, `last_run_at`, `next_run_at` |
| `AlertEvent` (`alert_events`) | `info`/`warning`/`critical` alerts across backup, cloud, verification, recovery, and anomaly categories |
| `AuditLog` (`audit_logs`) | Immutable trail of operator/scheduler actions (`backup_create`, `restore_execute`, `restore_production`, `backup_delete`, `retention_prune`, `schedule_update`) |

---

## 5. REST API Reference

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/` | Service summary and links to `/docs` and `/api/health` |
| `GET` | `/api/health` | PostgreSQL reachability, `pg_bin_dir`, cloud mode, and target DB info |
| `GET` | `/api/databases` | Lists non-template databases on the connected PostgreSQL server |
| `GET` | `/api/metrics` | Backup counts, local/S3 storage usage, measured RPO & RTO, open alerts |
| `GET` | `/api/backups` | List backup history (filterable by `category`, `status`, `limit`) |
| `POST` | `/api/backups/trigger` | Run an on-demand backup (`category`, `database_name`, `encrypt`, `upload_to_cloud`, `verify_after`, `simulate_cloud_failure`) |
| `POST` | `/api/backups/{backup_id}/verify` | Run SHA-256, `pg_restore --list`, and cloud verification |
| `GET` | `/api/backups/{backup_id}/verifications` | Retrieve verification audit history for a backup |
| `DELETE` | `/api/backups/{backup_id}` | Delete local + cloud backup artifacts (requires `X-Admin-Token` header) |
| `GET` | `/api/recoveries` | List past restore operations and measured RTO |
| `POST` | `/api/recoveries/restore` | Restore a backup into an isolated DB (or authorized production DB) |
| `GET` | `/api/schedules` | List `hourly`, `daily`, `weekly`, `monthly` schedule policies |
| `PUT` | `/api/schedules/{job_id}` | Update schedule trigger, enabled state, or retention count |
| `POST` | `/api/retention/run` | Trigger an immediate retention cleanup sweep |
| `GET` | `/api/alerts` | List operational alerts |
| `POST` | `/api/alerts/{alert_id}/acknowledge` | Acknowledge an alert |
| `GET` | `/api/audit` | List administrative audit log entries |
| `GET` | `/api/logs` | Tail recent secret-redacted lines from `logs/backup_logs.log` |
| `GET` | `/api/pitr/status` | Inspect PostgreSQL `archive_mode`, `wal_level`, WAL segments & base backups |
| `POST` | `/api/pitr/plan` | Generate `postgresql.conf` and `recovery.signal` config for a target timestamp |
| `POST` | `/api/pitr/base-backup` | Run `pg_basebackup` into `backups/base_backups/` |

---

## 6. Project Structure

```text
automated-db-backup-system/
├── backend/
│   ├── __init__.py
│   ├── main.py              # FastAPI app, REST endpoints, CORS, lifespan scheduler
│   ├── backup_engine.py     # pg_dump wrapper, encryption, SHA-256, S3 sync, anomaly eval
│   ├── recovery_engine.py   # Validation, isolated DB guard, pg_restore, table/row checks
│   ├── scheduler.py         # APScheduler job manager + retention policy enforcement
│   ├── cloud_storage.py     # AWS S3 (Boto3) + local_mock mirror with retry backoff
│   ├── verification.py      # SHA-256 verification, Fernet decrypt check, pg_restore --list
│   ├── anomaly.py           # Size/duration/failure-streak anomaly detection
│   ├── pitr.py              # WAL archive status, pg_basebackup, PITR config generator
│   └── notification.py      # Rotating logger with secret redaction, alerts, webhooks, audit
├── config/
│   ├── __init__.py
│   └── settings.py          # Pydantic settings (.env), PG bin auto-detection, redact_secrets
├── database/
│   ├── __init__.py
│   ├── connection.py        # SQLAlchemy engine/session + psycopg2 connection helper
│   ├── models.py            # ORM models for backups, verifications, recoveries, schedules, alerts, audits
│   └── sample_company_db.sql # Sample schema (employees, departments, audit_events) + seed data
├── docs/
│   └── screenshots/         # Dashboard, Recovery Console & PITR screenshots for README
├── backups/
│   ├── daily/.gitkeep
│   ├── weekly/.gitkeep
│   └── monthly/.gitkeep
├── logs/
│   └── .gitkeep
├── frontend/
│   ├── index.html
│   ├── package.json
│   ├── vite.config.js       # Proxies /api -> http://127.0.0.1:8001
│   └── src/
│       ├── api.js
│       ├── App.jsx
│       ├── main.jsx
│       └── styles.css
├── tests/
│   ├── conftest.py
│   ├── test_api.py
│   ├── test_backup.py
│   ├── test_integrity.py
│   ├── test_recovery.py
│   └── test_retention_and_s3.py
├── Automated_DB_Backup_Project_Guide.docx
├── Dockerfile.backend
├── Dockerfile.frontend
├── docker-compose.yml
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## 7. Quick Start (Local Setup)

### Prerequisites
- **Python 3.11+**
- **PostgreSQL** with client binaries (`pg_dump`, `pg_restore`, `pg_basebackup`)
- **Node.js 18+** & **npm**

### Step 1: Clone & Configure Environment
```powershell
git clone <your-repo-url>
cd automated-db-backup-system
Copy-Item .env.example .env
```
Edit `.env` and set your PostgreSQL credentials (`PG_PASSWORD`, `PG_USER`, `PG_DATABASE`, and optionally `ADMIN_AUTH_TOKEN`).

### Step 2: Create & Seed Sample Database
```powershell
psql -U postgres -c "CREATE DATABASE company_db;"
psql -U postgres -d company_db -f database/sample_company_db.sql
```

### Step 3: Start Backend API (FastAPI)
**Windows PowerShell:**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn backend.main:app --reload --port 8001
```
**Linux / macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --reload --port 8001
```

### Step 4: Start Frontend Dashboard (React + Vite)
```powershell
cd frontend
npm install
npm run dev
```
- **Dashboard:** `http://localhost:5174` (Vite automatically proxies `/api` requests to `http://127.0.0.1:8001`)
- **Swagger API Docs:** `http://127.0.0.1:8001/docs`

---

## 8. Running with Docker

`docker-compose.yml` brings up PostgreSQL 16 (automatically seeded with `database/sample_company_db.sql`), the FastAPI backend (with `postgresql-client` installed), and the React frontend:

```bash
docker compose up --build
```
- PostgreSQL: `localhost:5432`
- Backend API: `http://localhost:8000` (inside Compose)
- Frontend UI: `http://localhost:5173` (inside Compose)

---

## 9. AWS S3 & Encryption Setup

### Enable Backup Encryption (Fernet)
Generate a key and add it to `.env`:
```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
```env
BACKUP_ENCRYPTION_ENABLED=true
BACKUP_ENCRYPTION_KEY=<generated-fernet-key>
```

### Switch from Local Mirror to Real Amazon S3
1. Create an S3 bucket (recommended: enable **Versioning** and block public access).
2. Attach an IAM role or export least-privilege credentials (`s3:PutObject`, `s3:GetObject`, `s3:HeadObject`, `s3:DeleteObject`, `s3:ListBucket`) in your environment.
3. Update `.env`:
```env
CLOUD_STORAGE_MODE=s3
AWS_REGION=us-east-1
S3_BUCKET_NAME=your-company-db-backups
S3_PREFIX=postgresql/company_db
# Optional AWS KMS key ARN/ID:
AWS_KMS_KEY_ID=
```
> **Never commit `.env`, `.dump` files, encryption keys, or AWS access keys to Git.** `.gitignore` is pre-configured to exclude them.

---

## 10. Configuration Reference (`.env`)

| Variable | Default | Description |
| --- | --- | --- |
| `API_PORT` | `8001` | FastAPI listen port |
| `ADMIN_AUTH_TOKEN` | `change-me-in-production` | Required token (`X-Admin-Token` / `auth_token`) for deletion & production overwrite |
| `METADATA_DATABASE_URL` | `sqlite:///./logs/backup_metadata.db` | Control-plane metadata store (supports PostgreSQL URLs too) |
| `PG_HOST`, `PG_PORT`, `PG_USER`, `PG_PASSWORD`, `PG_DATABASE` | `localhost`, `5432`, `postgres`, `company_db` | Primary PostgreSQL connection settings |
| `RESTORE_TEST_DB` | `company_db_restore_test` | Default isolated database for recovery verification |
| `PG_BIN_DIR` | Auto-detected | Directory containing `pg_dump` / `pg_restore` |
| `CLOUD_STORAGE_MODE` | `local_mock` | `local_mock` (local S3 mirror) or `s3` (live AWS S3 via Boto3) |
| `RETENTION_HOURLY`, `DAILY`, `WEEKLY`, `MONTHLY` | `24`, `7`, `4`, `12` | Latest backups retained per tier |
| `MIN_REQUIRED_BACKUPS` | `1` | Minimum valid recovery points protected from deletion |
| `TARGET_RPO_MINUTES` / `TARGET_RTO_MINUTES` | `60` / `120` | Disaster recovery SLA targets tracked on the dashboard |

---

## 11. Testing & Verification

Run the automated backend test suite:
```powershell
pytest -v
```

### What the Test Suite Covers (12 Tests)
- `tests/test_backup.py`: Manual custom-format backup + cloud upload, Fernet encrypted backup + verification, safe failure on unreachable DB with password redaction in errors/logs.
- `tests/test_integrity.py`: Tampered backup detection via SHA-256 mismatch, statistical/rule-based anomaly flagging on sudden size drops.
- `tests/test_recovery.py`: Isolated database restore + RTO recording, rejection of corrupted backups before restore, rejection of unauthorized production overwrite.
- `tests/test_retention_and_s3.py`: Retention tier pruning + minimum backup protection, simulated S3 upload failure retries + critical alert creation, scheduled job execution.
- `tests/test_api.py`: End-to-end FastAPI endpoints (`/api/health`, `/api/backups/trigger`, `/api/backups/{id}/verify`, `/api/metrics`, `/api/schedules`, `/api/pitr/plan`, authorized/unauthorized `DELETE`).

*(Note: `tests/conftest.py` mocks `pg_dump` and `pg_restore` subprocesses so tests run deterministically without requiring a live PostgreSQL instance.)*

Verify frontend production build:
```powershell
cd frontend
npm run build
```

---

## 12. Security & RPO/RTO Design

- **Least Privilege & Secret Hygiene:** Database passwords are passed via `PGPASSWORD` in subprocess environment variables and scrubbed by `redact_secrets()` before writing logs or alerts.
- **Destructive Action Guards:** Backup deletion requires `X-Admin-Token`, and overwriting the primary database requires explicit `allow_production_overwrite=true` + valid `ADMIN_AUTH_TOKEN`, with every attempt recorded in `AuditLog`.
- **RPO & RTO Tracking:**
  - **RPO (Recovery Point Objective):** Measured in minutes since the latest successful backup vs `TARGET_RPO_MINUTES`.
  - **RTO (Recovery Time Objective):** Measured in seconds per restore operation (`pg_restore` + table/row verification) vs `TARGET_RTO_MINUTES`.

---

## 13. Interview Quick-Reference

- **Elevator Pitch:** *"I built an automated PostgreSQL backup and disaster recovery platform using Python, FastAPI, APScheduler, Boto3, and React. It creates compressed/encrypted `pg_dump` backups, hashes them with SHA-256, replicates them to S3 with retry logic, verifies archive structure with `pg_restore --list`, enforces safe retention rules, and isolates all restore tests in a separate database while measuring RPO and RTO."*
- **Why checksums alone aren't enough:** SHA-256 verifies a file wasn't altered on disk or during transfer, while `pg_restore --list` and isolated restores prove PostgreSQL can actually read and restore the tables and rows.
- **`pg_dump` vs PITR:** `pg_dump` gives point-in-snapshot logical backups; PITR pairs physical `pg_basebackup` snapshots with continuous WAL archiving to recover to an exact timestamp.

---

## 14. Future Enhancements

- Multi-engine support (MySQL / MariaDB adapters)
- Cross-region S3 replication and immutable Object Lock policies
- Automated periodic restore-drill scheduler
- Role-based access control (RBAC) for dashboard operators
- Terraform modules for provisioning AWS S3, KMS, and IAM roles
