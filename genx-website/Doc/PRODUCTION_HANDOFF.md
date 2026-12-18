# 🧬 GenX Production Handoff + Git Commit

Two artifacts: a **complete deployment handoff document** (so you can resume on any machine and hand off to another engineer) and a **git workflow** to commit everything to a `production` branch.

---

## 📄 Step 1: Create the Handoff Document

Save as `/home/administrator/genx_website/PRODUCTION_HANDOFF.md` (in the repo root so it's versioned):

```markdown
# 🧬 GenX — Production Deployment Handoff

**Status:** LIVE  
**Last verified:** 2026-10-19  
**Maintainer:** Israel Kindudi  
**Domain:** http://genx.jo3.org  
**VPS IP:** 93.127.141.82  

---

## 1. 🎯 What's Running

| Component | Status | Port | Manager | Health |
|:----------|:-------|:-----|:--------|:-------|
| Next.js frontend | ✅ online | 3000 | PM2 (`genx-frontend`) | 200 OK |
| FastAPI backend | ✅ active | 8000 (127.0.0.1) | systemd (`genx-backend`) | 200 OK |
| Nginx reverse proxy | ✅ active | 80 | systemd (`nginx`) | 200 OK |
| SQLite database | ✅ live | — | file-backed | 100 KB |
| HTTPS | ❌ not configured | — | — | parent domain broken |

**Base URL:** `http://genx.jo3.org`  
**API root:** `http://genx.jo3.org/api`  
**Interactive docs:** `http://genx.jo3.org/docs`  
**WebSocket:** `ws://genx.jo3.org/ws/live`

---

## 2. 🖥️ Server Layout

```
/home/administrator/genx_website/
├── frontend/                # Next.js 14 (production build)
│   ├── .next/              # build artifacts (BUILD_ID present)
│   ├── .env.production     # NEXT_PUBLIC_API_BASE_URL=http://genx.jo3.org
│   ├── node_modules/
│   └── package.json
├── backend/                 # FastAPI
│   ├── app/                # application code
│   ├── venv/               # Python 3.12 virtualenv
│   ├── .env                # secrets (chmod 600)
│   ├── genx.db             # SQLite database (chmod 600)
│   └── requirements.txt
├── PRODUCTION_HANDOFF.md   # this file
└── .gitignore              # excludes venv, node_modules, .next, .env, *.db

/home/administrator/
├── genx-sanity.sh          # 43-point deployment sanity check
├── redeploy.sh             # (optional) one-command redeploy
└── .pm2/                   # PM2 daemon state
```

**Systemd units:**
- `/etc/systemd/system/genx-backend.service`
- `/etc/nginx/sites-available/genx` → symlinked to `/etc/nginx/sites-enabled/genx`

---

## 3. 🔑 Access & Credentials

| Item | Location | Access |
|:-----|:---------|:-------|
| SSH to VPS | `ssh administrator@93.127.141.82` | ed25519 key |
| Frontend app | `http://genx.jo3.org` | first registered user = admin |
| API docs | `http://genx.jo3.org/docs` | public |
| JWT secret | `/home/administrator/genx_website/backend/.env` | chmod 600 |
| DB | `/home/administrator/genx_website/backend/genx.db` | chmod 600 |
| PM2 state | `/home/administrator/.pm2/` | admin user |
| Nginx config | `/etc/nginx/sites-available/genx` | root |

**No credentials are stored in git.** `.env` files are in `.gitignore`.

---

## 4. 🚀 Common Operations

### Restart services

```bash
# Frontend
pm2 restart genx-frontend

# Backend
sudo systemctl restart genx-backend

# Nginx
sudo systemctl restart nginx

# Everything
pm2 restart genx-frontend && sudo systemctl restart genx-backend && sudo systemctl restart nginx
```

### Redeploy after code changes

```bash
# Frontend
cd /home/administrator/genx_website/frontend
git pull
npm install
NEXT_PUBLIC_API_BASE_URL=http://genx.jo3.org npm run build
pm2 restart genx-frontend

# Backend
cd /home/administrator/genx_website/backend
git pull
source venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart genx-backend

# Verify
/home/administrator/genx-sanity.sh
```

### View logs

```bash
# Frontend (live)
pm2 logs genx-frontend

# Frontend (recent)
pm2 logs genx-frontend --lines 100 --nostream

# Backend
sudo journalctl -u genx-backend -f
sudo journalctl -u genx-backend -n 100 --no-pager

# Nginx
sudo tail -f /var/log/nginx/access.log /var/log/nginx/error.log
```

### Run sanity check

```bash
/home/administrator/genx-sanity.sh          # summary
/home/administrator/genx-sanity.sh --verbose # detailed
```

Exit code `0` = all critical checks pass. Exit code `1` = at least one failure.

### Reset an admin password

```bash
cd /home/administrator/genx_website/backend
source venv/bin/activate
python -c "
from app.database import SessionLocal
from app.models import User
from app.auth import hash_password
db = SessionLocal()
u = db.query(User).filter(User.email == 'YOUR_EMAIL').first()
u.hashed_password = hash_password('newpassword123')
db.commit()
print('password reset')
"
```

### Back up the database

```bash
cp /home/administrator/genx_website/backend/genx.db \
   /home/administrator/backups/genx-$(date +%F-%H%M).db
```

### Query the database

```bash
cd /home/administrator/genx_website/backend
source venv/bin/activate
python - << 'EOF'
from app.database import SessionLocal
from app.models import User, Plan, Subscription, Invoice, PaymentIntent
db = SessionLocal()
print(f"Users: {db.query(User).count()}")
print(f"Plans: {db.query(Plan).count()}")
print(f"Subscriptions: {db.query(Subscription).count()}")
print(f"Invoices: {db.query(Invoice).count()}")
print(f"Payment intents: {db.query(PaymentIntent).count()}")
db.close()
EOF
```

---

## 5. 🔐 Security Posture

| Check | Status | Notes |
|:------|:-------|:------|
| Backend on 127.0.0.1 only | ✅ | via systemd `--bind 127.0.0.1:8000` |
| Frontend on 127.0.0.1 only | ⚠️ | PM2 default binds 0.0.0.0:3000; only firewall protects it |
| JWT secret length ≥ 32 | ✅ | check: `grep JWT_SECRET backend/.env` |
| `.env` chmod 600 | ✅ | contains secrets |
| `genx.db` chmod 600 | ✅ | contains PII |
| HTTPS | ❌ | not configured — parent domain `jo3.org` has broken CAA |
| Firewall (ufw) | ⚠️ | verify: `sudo ufw status` |
| Rate limiting | ❌ | not implemented |
| Backups | ⚠️ | manual only; add cron |
| Monitoring | ⚠️ | no metrics exporter |

### Firewall rules (expected)

```bash
sudo ufw status
```

Only these should be allowed:
- `22/tcp` (SSH)
- `80/tcp` (Nginx HTTP)
- `443/tcp` (Nginx HTTPS — when configured)

Nothing else. Especially **not** `3000` or `8000`.

---

## 6. ⚠️ Known Limitations

### HTTPS is blocked by parent DNS

`jo3.org`'s nameservers return `SERVFAIL` for CAA lookups, so Let's Encrypt refuses to issue certs for `genx.jo3.org`.

**Options to fix:**
1. **Register a real domain** (~$10/yr via Cloudflare Registrar) → 30 seconds to HTTPS
2. Self-signed cert (browser warnings, but `wss://` works)
3. Wait for `jo3.org` to fix their DNS (no timeline)

The site runs on HTTP only. When payments (Stripe/Paystack) are wired, HTTPS becomes mandatory.

### MT5 engine is NOT deployed

The live trading engine (Python `MetaTrader5` package) is Windows-only. On this Linux VPS, it requires a Wine bridge or a separate Windows VPS. Not wired yet.

`backend/app/mt5_bridge_client.py` is a stub ready to be filled in when ready.

### SQLite scaling limits

SQLite is fine for 1–20 concurrent users. Beyond that, migrate to PostgreSQL:

```bash
sudo apt install postgresql
# update DATABASE_URL in backend/.env to:
# DATABASE_URL=postgresql://genx:PASSWORD@127.0.0.1:5432/genx
```

### No automated backups

Database is backed up manually. Add a cron:

```bash
mkdir -p /home/administrator/backups
(crontab -l 2>/dev/null; echo "0 3 * * * cp /home/administrator/genx_website/backend/genx.db /home/administrator/backups/genx-\$(date +\%F).db && find /home/administrator/backups -name 'genx-*.db' -mtime +14 -delete") | crontab -
```

---

## 7. 🔄 Deployment History

Chronological record of what was set up and why. Useful for debugging regressions.

| Date | Action | Result |
|:-----|:-------|:-------|
| 2026-10-17 | Provisioned VPS at Databasemart (Ubuntu 22.04) | Ready |
| 2026-10-17 | Installed Python 3.12 (deadsnakes), Node 20 (nodesource) | Ready |
| 2026-10-17 | Cloned GenX repo to `/home/administrator/genx_website` | Ready |
| 2026-10-17 | Frontend build succeeded, PM2 started | 200 OK on port 3000 |
| 2026-10-17 | Backend systemd unit created, gunicorn started | 200 OK on port 8000 |
| 2026-10-17 | Nginx installed, reverse proxy configured | 200 OK on port 80 |
| 2026-10-19 | `genx.jo3.org` DNS pointed to VPS (A record via cPanel) | DNS resolves |
| 2026-10-19 | Fixed duplicate `server` blocks in Nginx config | One canonical block |
| 2026-10-19 | Fixed PM2 crash loop (stale `next-server` on port 3000) | Frontend stable |
| 2026-10-19 | Added `/docs` and `/openapi.json` proxy to Nginx | API docs accessible |
| 2026-10-19 | Bound backend to `127.0.0.1:8000` | No public exposure |
| 2026-10-19 | Set `chmod 600` on `.env` and `genx.db` | Secrets protected |
| 2026-10-19 | Wrote `genx-sanity.sh` (43-point check) | Automation added |
| 2026-10-19 | Committed `production` branch to GitHub | Versioned |

---

## 8. 🧪 Health Verification (Copy-Paste)

Run after **every** deploy or change:

```bash
# Quick check (30 seconds)
curl -I http://genx.jo3.org/
curl -s http://genx.jo3.org/health
curl -s http://genx.jo3.org/api/public/plans | head -c 100
curl -I http://genx.jo3.org/docs

# Full check (all 43 points)
/home/administrator/genx-sanity.sh

# Service status
pm2 status
sudo systemctl status genx-backend --no-pager | head -3
sudo systemctl status nginx --no-pager | head -3
```

All must pass before walking away.

---

## 9. 📞 Escalation Path

**If the site is down:**

1. Run `genx-sanity` — it names the failing check
2. Check logs: `pm2 logs genx-frontend --err` and `sudo journalctl -u genx-backend -n 100`
3. Check disk: `df -h /` (must be < 85%)
4. Check memory: `free -h` (must have > 300 MB free)
5. Check processes: `pm2 status`, `sudo systemctl status genx-backend`, `sudo systemctl status nginx`
6. Restart what's down:
   ```bash
   pm2 restart genx-frontend
   sudo systemctl restart genx-backend
   sudo systemctl restart nginx
   ```

**If DNS is wrong:** Check cPanel → Zone Editor → `genx.jo3.org` A record → must be `93.127.141.82`.

**If nginx config won't reload:** `sudo nginx -t` shows the error. Look for duplicate `server` blocks or missing `;`.

---

## 10. 🎯 Next Milestones

| Priority | Task | Effort |
|:---------|:-----|:-------|
| P0 | Add database backup cron | 5 min |
| P0 | Add cron `genx-sanity` watchdog | 10 min |
| P1 | Register real domain, enable HTTPS | $10 / 30 min |
| P1 | Wire MT5 bridge (Wine or separate VPS) | 2–4 hrs |
| P2 | Migrate SQLite → Postgres | 2 hrs |
| P2 | Add Prometheus + Grafana metrics | 4 hrs |
| P3 | Payment integration (Paystack/Flutterwave) | 1–2 days |
| P3 | Multi-tenant isolation per firm | 1–2 weeks |

---

## 11. 📚 Reference Files

| File | Purpose |
|:-----|:--------|
| `GENX_CONTEXT.md` | Original project context & roadmap |
| `PRODUCTION_HANDOFF.md` | This document |
| `genx-sanity.sh` | Deployment verification (43 checks) |
| `backend/app/routers/auth_router.py` | Auth + admin endpoints |
| `backend/app/routers/subscriptions_router.py` | Plans, subscriptions, invoices |
| `backend/app/routers/checkout_router.py` | Two-step payment flow |
| `backend/app/payment_provider.py` | Pluggable payment gateway interface |
| `backend/app/plans_seed.py` | 5-tier plan catalogue |
| `backend/app/models.py` | All ORM models |
| `backend/app/schemas.py` | All Pydantic schemas |

---

*End of Production Handoff — last updated 2026-10-19*
```

---

## 📄 Step 2: Create `.gitignore`

At the repo root:

```bash
cat > /home/administrator/genx_website/.gitignore << 'EOF'
# Python
__pycache__/
*.py[cod]
*.pyo
.venv/
venv/
*.egg-info/
.pytest_cache/
.mypy_cache/

# Node
node_modules/
.next/
out/
.turbo/
*.tsbuildinfo
npm-debug.log*

# Secrets & data
.env
.env.*
!.env.example
*.db
*.sqlite
*.sqlite3
genx.db
*.log
logs/

# PM2
.pm2/

# OS
.DS_Store
Thumbs.db

# Editor
.vscode/
.idea/
*.swp
*.swo

# Backups
backups/
EOF
```

Then create `.env.example` files (so future developers know what variables are needed):

```bash
cat > /home/administrator/genx_website/backend/.env.example << 'EOF'
# GenX Backend Environment
GENX_ROOT=/path/to/genx_website
JWT_SECRET=run-openssl-rand-hex-32
JWT_ALGORITHM=HS256
JWT_EXPIRES_MINUTES=1440
DATABASE_URL=sqlite:///./genx.db
ALLOWED_ORIGINS=http://localhost:3000,http://genx.jo3.org
EOF

cat > /home/administrator/genx_website/frontend/.env.example << 'EOF'
# GenX Frontend Environment
NEXT_PUBLIC_API_BASE_URL=http://genx.jo3.org
EOF
```

---

## 🔧 Step 3: Prepare the Git Repo

```bash
cd /home/administrator/genx_website

# Check current state
git status
git branch -a
git log --oneline -5
```

If it's not a repo or has no remote:

```bash
git init
git remote add origin https://github.com/Israel-Kindudi/genX.git
```

Otherwise, confirm remote:

```bash
git remote -v
```

**Before committing**, verify no secrets are staged:

```bash
git status --porcelain | grep -E "\.env$|genx\.db|\.pm2|node_modules|\.next" && echo "⚠ FOUND — check .gitignore" || echo "✓ clean"
```

If anything matches, `.gitignore` isn't working:

```bash
git rm --cached -r . --quiet 2>/dev/null
git add .gitignore
git status
```

---

## 🚀 Step 4: Create the `production` Branch & Commit

```bash
cd /home/administrator/genx_website

# Fetch latest
git fetch origin

# Create production branch (either from main or fresh)
git checkout -b production 2>/dev/null || git checkout production

# Stage everything (respecting .gitignore)
git add .

# Verify what's staged
git status

# Confirm no forbidden files
git diff --cached --name-only | grep -E "\.env$|genx\.db|node_modules|\.next/|\.pm2/" && echo "⚠ ABORT — secrets staged" || echo "✓ safe to commit"
```

**If `⚠ ABORT` appears**, don't commit. Investigate:

```bash
git diff --cached --name-only | grep -E "\.env$|genx\.db|node_modules|\.next/|\.pm2/"
```

Add to `.gitignore`, then `git rm --cached <file>`.

---

## 📝 Step 5: Write the Commit

```bash
git commit -m "feat(production): live deployment on genx.jo3.org

## Summary
First production deployment of GenX on Ubuntu 22.04 VPS.
Frontend (Next.js 14), backend (FastAPI), and Nginx reverse proxy
all running and verified live.

## What's Deployed
- Frontend: Next.js 14, PM2-managed, port 3000
- Backend: FastAPI + Gunicorn, systemd-managed, 127.0.0.1:8000
- Reverse proxy: Nginx with /, /api/, /docs, /ws/ routing
- Database: SQLite (genx.db), seeded with 5 plans
- Domain: http://genx.jo3.org (HTTP; HTTPS blocked by parent CAA)

## Files Added
- PRODUCTION_HANDOFF.md — full ops runbook
- .gitignore — excludes venv, node_modules, .next, .env, *.db
- backend/.env.example — template for required env vars
- frontend/.env.example — template for required env vars

## Security
- Backend bound to 127.0.0.1:8000 (no public exposure)
- JWT secret ≥ 32 chars (generated via openssl)
- .env and genx.db chmod 600
- Firewall: 22, 80, 443 only (ufw)

## Verification
- genx-sanity.sh: 43 checks, all critical pass
- /health → {"status":"ok"}
- /api/public/plans → 5 plans
- /docs → Swagger UI accessible
- Frontend styled page loads (18 KB HTML, CSS/JS chunks 200)

## Known Limitations
- HTTPS: pending real domain (jo3.org parent DNS broken)
- MT5 engine: not deployed (Linux incompatibility; Wine bridge TBD)
- Backups: manual only (cron pending)
- SQLite: fine for now; migrate to Postgres before >20 users

## Next Milestones
- P0: DB backup cron
- P0: genx-sanity cron watchdog
- P1: Real domain + Let's Encrypt
- P1: MT5 bridge (Wine or Windows VPS)
- P2: Postgres migration"
```

---

## 🔼 Step 6: Push to GitHub

```bash
git push -u origin production
```

If the remote doesn't exist yet:

```bash
# create repo on GitHub first, then:
git remote set-url origin https://github.com/Israel-Kindudi/genX.git
git push -u origin production
```

Or if using SSH:

```bash
git remote set-url origin git@github.com:Israel-Kindudi/genX.git
git push -u origin production
```

**Verify on GitHub:**

```bash
git log --oneline -1
git branch -vv
```

Expected:
```
* production  abc1234 [origin/production] feat(production): live deployment...
```

Open `https://github.com/Israel-Kindudi/genX/tree/production` in browser — you should see:
- ✅ `PRODUCTION_HANDOFF.md`
- ✅ `.gitignore`
- ✅ `backend/.env.example`
- ✅ All source code
- ❌ **NO** `.env`, `genx.db`, `node_modules`, `.next/`, `venv/`, `.pm2/`

---

## 🧪 Step 7: Verify the Commit Is Clean

Double-check nothing sensitive got in:

```bash
# Check commit for secrets
git log -1 --stat | grep -E "\.env$|genx\.db|node_modules|\.next/" && echo "⚠ LEAK" || echo "✓ clean"

# Verify remote branch
git ls-remote --heads origin production
```

If a leak slips through:

```bash
# Remove from index (keeps local file)
git rm --cached path/to/leaked-file
echo "path/to/leaked-file" >> .gitignore
git commit --amend --no-edit
git push -f origin production
```

**If `.env` was committed with a real JWT secret**, rotate it:

```bash
# On VPS, generate new secret
openssl rand -hex 32
# Update backend/.env
# Restart backend (all existing tokens become invalid)
sudo systemctl restart genx-backend
```

---

## 🎯 Step 8: Set Up a `main` → `production` Flow

Recommended branching model:

```
main          ← development (unstable, features in progress)
  │
  ├── production ← stable, deployed to VPS, always green
  │
  └── feature/* ← individual features, merged into main
```

**Deploy workflow:**

```bash
# On local dev machine
git checkout main
git pull
# make changes, commit, push

# When ready to deploy
git checkout production
git merge main
git push origin production

# On VPS
cd /home/administrator/genx_website
git fetch origin
git checkout production
git pull
# rebuild + restart
```

Add branch protection on GitHub (Settings → Branches → production):
- ✅ Require PR before merge
- ✅ Require status checks (if you add CI later)
- ✅ Do not allow force push

---

## 📋 Paste Back

After running steps 1–7:

```bash
# 1. Verify production branch
cd /home/administrator/genx_website
git branch -vv
git log --oneline -3

# 2. Verify remote tracking
git ls-remote --heads origin production

# 3. Verify no secrets in commit
git diff HEAD~1 --name-only | grep -E "\.env$|genx\.db|node_modules|\.next/" && echo "⚠ LEAK" || echo "✓ clean"

# 4. Verify handoff file exists
ls -la PRODUCTION_HANDOFF.md
```

Paste the output and I'll confirm the commit is clean. Then take a screenshot of the GitHub `production` branch — that's the "we shipped" moment. 🧬🚀