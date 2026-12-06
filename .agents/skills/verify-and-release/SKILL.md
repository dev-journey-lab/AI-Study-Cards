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
Use a unique Compose project name, isolated host ports, fail-fast execution
(`bash -euo pipefail`), and programmatic container/volume isolation checks
before any write or `down -v` cleanup so existing learning progress and user
accounts in the default `study_data` volume are never touched.

```bash
bash -euo pipefail <<'EOF'
SMOKE_PROJECT="study-smoke-$(date +%s)-$$"
EXPECTED_VOL="${SMOKE_PROJECT}_study_data"
SMOKE_OVERRIDE="$(mktemp -t compose-smoke-override.XXXXXX.yaml)"
AUTH_BODY="$(mktemp -t compose-smoke-auth.XXXXXX.json)"
ISOLATION_VERIFIED=0

cleanup() {
  if [ "$ISOLATION_VERIFIED" -eq 1 ]; then
    local vol_proj=""
    vol_proj="$(docker volume inspect "$EXPECTED_VOL" --format '{{index .Labels "com.docker.compose.project"}}' 2>/dev/null || true)"
    if [ "$vol_proj" = "$SMOKE_PROJECT" ]; then
      docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" --profile auth down -v >/dev/null 2>&1 || true
    fi
  fi
  rm -f "$SMOKE_OVERRIDE" "$AUTH_BODY"
}
trap cleanup EXIT

cat > "$SMOKE_OVERRIDE" <<'YAML'
services:
  study-api:
    ports: !override
      - "127.0.0.1:18787:8787"
  study-api-auth:
    ports: !override
      - "127.0.0.1:18788:8787"
YAML

verify_isolated_mount() {
  ISOLATION_VERIFIED=0
  local service="$1"
  local cid
  cid="$(docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" --profile auth ps -q "$service")"
  test -n "$cid"
  local proj vol vol_proj
  proj="$(docker inspect "$cid" --format '{{index .Config.Labels "com.docker.compose.project"}}')"
  vol="$(docker inspect "$cid" --format '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Name}}{{end}}{{end}}')"
  vol_proj="$(docker volume inspect "$EXPECTED_VOL" --format '{{index .Labels "com.docker.compose.project"}}')"
  if [ "$proj" != "$SMOKE_PROJECT" ] || [ "$vol" != "$EXPECTED_VOL" ] || [ "$vol_proj" != "$SMOKE_PROJECT" ]; then
    echo "ERROR: isolation check failed for $service (project=$proj, volume=$vol, vol_project=$vol_proj, expected=$EXPECTED_VOL)" >&2
    return 1
  fi
  ISOLATION_VERIFIED=1
}

# Check 1: Build, wait for HEALTHCHECK, verify isolation + /api/health (200)
ISOLATION_VERIFIED=0
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" up -d --build --wait
verify_isolated_mount study-api
curl -fsS http://127.0.0.1:18787/api/health \
  | python3 -c "import json, sys; d = json.load(sys.stdin); assert d == {'status': 'ok', 'auth_required': False}, d"

# Check 2: SQLite Volume persistence across container recreation
curl -fsS -X PUT http://127.0.0.1:18787/api/progress \
  -H "Content-Type: application/json" \
  -d '{"topic":"git","card_id":1,"status":"mastered"}' > /dev/null
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" down
ISOLATION_VERIFIED=0
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" up -d --build --wait
verify_isolated_mount study-api
curl -fsS "http://127.0.0.1:18787/api/progress?topic=git" \
  | python3 -c "import json, sys; d = json.load(sys.stdin); assert d['items'].get('1') == 'mastered', d"

# Check 3: Multi-user --require-auth returns 200 on /api/health and 401 on /api/progress
ISOLATION_VERIFIED=0
docker compose -p "$SMOKE_PROJECT" -f compose.yaml -f "$SMOKE_OVERRIDE" --profile auth up -d --build --wait study-api-auth
verify_isolated_mount study-api-auth
curl -fsS http://127.0.0.1:18788/api/health \
  | python3 -c "import json, sys; d = json.load(sys.stdin); assert d == {'status': 'ok', 'auth_required': True}, d"
status_code="$(curl -s -o "$AUTH_BODY" -w "%{http_code}" "http://127.0.0.1:18788/api/progress?topic=git")"
test "$status_code" = "401"
python3 -c "import json, sys; d = json.load(open(sys.argv[1])); assert d.get('code') == 'UNAUTHORIZED', d" "$AUTH_BODY"

echo "ALL 3 ISOLATED DOCKER SMOKE CHECKS PASSED ($SMOKE_PROJECT)"
EOF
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
