---
name: verify-and-release
description: >-
  Two-phase verification and release runbook for AI-Study-Cards: Phase A runs
  the full test suite, AI explain eval, guardrails, and isolated Docker Compose
  smoke checks before review; Phase B executes the --no-ff merge, push, CI SHA
  check, and GitHub Pages verification after explicit user authorization.
---

# Verify and Release Runbook (AI-Study-Cards)

Run all commands from the repository root (`git rev-parse --show-toplevel`).
Report actual test counts from command output; do not hardcode totals.

---

## Phase A — Verify (Before Review / Pre-Merge)

Always complete Phase A and report layered results to the user before any merge.

### 1. Local Tests, AI Eval, Guardrails, and Diff Hygiene
```bash
python3 -m unittest discover -s tests -v
python3 scripts/run_explain_eval.py
python3 -O scripts/verify_ai_guardrails.py
git diff main --check
```

### 2. Isolated Docker Compose Verification (When Docker / Compose / Runtime Changed)
Use a unique Compose project name and isolated host ports so existing learning
progress and user accounts in the default `study_data` volume are never touched.

```bash
SMOKE_PROJECT="study-smoke-$(date +%s)-$$"
SMOKE_OVERRIDE="$(mktemp -t compose-smoke-override.XXXXXX.yaml)"
cat > "$SMOKE_OVERRIDE" <<'EOF'
services:
  study-api:
    ports: !override
      - "127.0.0.1:18787:8787"
  study-api-auth:
    ports: !override
      - "127.0.0.1:18788:8787"
EOF

# Check 1: Build, wait for HEALTHCHECK, verify /api/health -> 200
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" up -d --build --wait
curl -fsS http://127.0.0.1:18787/api/health

# Check 2: SQLite Volume persistence across container recreation
curl -fsS -X PUT http://127.0.0.1:18787/api/progress \
  -H "Content-Type: application/json" \
  -d '{"topic":"git","card_id":1,"status":"mastered"}'
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" down
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" up -d --build --wait
curl -fsS "http://127.0.0.1:18787/api/progress?topic=git"

# Check 3: Multi-user --require-auth returns 401 on unauthenticated request
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" --profile auth up -d --build --wait study-api-auth
curl -fsS http://127.0.0.1:18788/api/health
curl -i "http://127.0.0.1:18788/api/progress?topic=git"

# Confirm only the isolated smoke volume is mounted before removing it with -v
docker inspect "${SMOKE_PROJECT}-study-api-1" --format '{{range .Mounts}}{{.Name}}{{end}}'
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" --profile auth down -v
rm -f "$SMOKE_OVERRIDE"
```

> **macOS Troubleshooting**: If `docker` or `docker-credential-desktop` is not in
> `PATH` under Docker Desktop, prepend `/Applications/Docker.app/Contents/Resources/bin`
> to `PATH` before running the commands above.

---

## Phase B — Release (Only After Explicit User Authorization)

Never merge or push to `main` automatically after Phase A. Execute Phase B only
when the user explicitly authorizes merging in the current turn.

```bash
git checkout main
git merge --no-ff <feature-branch> -m "merge: <concise summary>"
MERGE_SHA="$(git rev-parse HEAD)"
git push origin main
```

### Post-Release Verification (Report Each Layer Separately)
1. **GitHub Actions CI**: Check the workflow run triggered for `$MERGE_SHA` at
   `https://github.com/dev-journey-lab/AI-Study-Cards/actions` (or via `gh run list --commit "$MERGE_SHA"` if `gh` is available) and report whether `verify` and `docker-smoke` are passed or still pending.
2. **GitHub Pages Availability vs. Fresh Deployment**:
   ```bash
   curl -sI https://dev-journey-lab.github.io/AI-Study-Cards/
   ```
   Report HTTP `200` availability separately from fresh deployment evidence (e.g., `last-modified` / updated content or the Pages deployment job for `$MERGE_SHA`).
