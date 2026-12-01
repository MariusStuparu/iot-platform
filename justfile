username := "mariusstuparu"
project := "iot-platform_"
docker_hub := username + "/"
platform := "linux/arm64"

apps := "api archiver ingester mosquitto midea-bridge tado-local weather-bridge llm-analyst ml-analyst mailer dashboard"

default:
    @just --list

_app-version app:
    @if [ -f ./{{app}}/pyproject.toml ]; then \
        grep '^version' ./{{app}}/pyproject.toml | head -1 | sed 's/.*"\(.*\)"/\1/'; \
    fi

# Start the Docker Desktop engine (headless, no dashboard) if it isn't already up.
_docker-up:
    #!/usr/bin/env sh
    docker info >/dev/null 2>&1 && exit 0
    echo "Docker engine not running — starting Docker Desktop..."
    docker desktop start --timeout 180 || { echo "Docker Desktop failed to start" >&2; exit 1; }
    docker info >/dev/null 2>&1 || { echo "Docker engine still unreachable" >&2; exit 1; }

build app: _docker-up
    #!/usr/bin/env sh
    echo "Building {{app}}..."
    docker buildx build --platform {{platform}} --load -t {{docker_hub}}{{project}}{{app}}:latest -f ./{{app}}/Dockerfile .
    version=$(just _app-version {{app}})
    if [ $version ]; then
        echo "Tagging {{app}} as ${version}..."
        docker tag {{docker_hub}}{{project}}{{app}}:latest {{docker_hub}}{{project}}{{app}}:${version}
    fi

push app: _docker-up
    #!/usr/bin/env sh
    echo "Publishing {{app}}..."
    mkdir -p .just-cache
    docker push {{docker_hub}}{{project}}{{app}}:latest | tee .just-cache/{{app}}.push.log
    grep -oE 'sha256:[a-f0-9]{64}' .just-cache/{{app}}.push.log | tail -1 > .just-cache/{{app}}.digest
    version=$(just _app-version {{app}})
    if [ -n "$version" ]; then
        echo "Pushing {{app}} ${version}..."
        docker push {{docker_hub}}{{project}}{{app}}:${version}
    fi

deploy-db: _docker-up
    @echo "Deploying db to Kubernetes..."
    kubectl apply -f ./k8s/db.yaml
    kubectl -n iot rollout restart statefulset/timescaledb

# Runs on the beehive (QNAP) cluster (context `default`). First-time setup
# (layout/bucket/key) and the completed MinIO→Garage cutover are in docs/garage-migration.md.
# Admin HTTP API is disabled (no GARAGE_ADMIN_TOKEN); manage via the `garage` CLI
# over RPC, e.g. `kubectl --context default -n iot exec statefulset/garage -- /garage status`.
# Deploy Garage S3 object store to the beehive (QNAP) cluster
deploy-garage: _docker-up
    @echo "Deploying garage to the beehive (QNAP) cluster..."
    kubectl --context default apply -f ./k8s/garage.yaml
    kubectl --context default -n iot delete pod -l app=garage --ignore-not-found

build-push-db-multiarch: _docker-up
    @echo "Building and pushing db image for linux/arm64,linux/amd64..."
    docker buildx build --platform linux/arm64,linux/amd64 --push -t {{docker_hub}}{{project}}db:latest -f ./db/Dockerfile .

deploy-infra: _docker-up build-push-db-multiarch (deploy-db) (build-deploy "mosquitto")

bootstrap:
    @echo "Applying namespace and secrets..."
    kubectl create namespace iot
    kubectl apply -f ./k8s/namespace.yaml
    kubectl apply -f ./k8s/secrets.yaml

secrets:
    kubectl apply -f ./k8s/secrets.yaml

# Most main-container images use imagePullPolicy: IfNotPresent (see CLAUDE.md —
# a whole-house power loss left containerd unable to resolve DNS for ~20min,
# and `Always` blocked every pod on that even though the correct image was
# already cached on the node). That trades away automatic pickup of a fresh
# `:latest` push, so `deploy` restores it explicitly: pin the digest `just
# push` just captured via `kubectl set image`, which forces a real pull of
# exactly that content regardless of pull policy. Falls back to the old
# apply+bounce (relying on whatever pull policy the manifest declares) when no
# digest was captured (deploy without a preceding push/fresh clone).
deploy app: _docker-up
    #!/usr/bin/env sh
    echo "Deploying {{app}} to Kubernetes..."
    kubectl apply -f ./k8s/{{app}}.yaml
    if [ -s .just-cache/{{app}}.digest ]; then
        digest=$(cat .just-cache/{{app}}.digest)
        echo "Pinning {{app}} to ${digest}..."
        kubectl -n iot set image deployment/{{app}} {{app}}={{docker_hub}}{{project}}{{app}}@${digest}
    else
        kubectl -n iot delete pod -l app={{app}} --ignore-not-found
    fi

deploy-all: _docker-up
    @echo "Deploying full platform..."
    kubectl apply -f ./k8s/mosquitto.yaml
    kubectl apply -f ./k8s/db.yaml
    @echo "Waiting for infrastructure..."
    kubectl -n iot wait --for=condition=ready pod -l app=timescaledb --timeout=120s
    kubectl -n iot wait --for=condition=ready pod -l app=mosquitto --timeout=60s
    kubectl apply -f ./k8s/ingester.yaml
    kubectl apply -f ./k8s/api.yaml
    kubectl apply -f ./k8s/archiver.yaml
    kubectl apply -f ./k8s/midea-bridge.yaml
    kubectl apply -f ./k8s/tado-local.yaml
    kubectl apply -f ./k8s/weather-bridge.yaml
    kubectl apply -f ./k8s/llm-analyst.yaml
    kubectl apply -f ./k8s/ml-analyst.yaml
    kubectl apply -f ./k8s/mailer.yaml
    kubectl apply -f ./k8s/dashboard.yaml

# Deploy DR database + sync to the beehive (QNAP) cluster (context `default`)
deploy-db-dr: _docker-up
    @echo "Deploying DR database to the beehive (QNAP) cluster..."
    kubectl --context default apply -f k8s/db-dr.yaml
    kubectl --context default apply -f k8s/db-dr-sync.yaml
    kubectl --context default -n iot rollout status statefulset/timescaledb-dr

port-forward:
    @echo "Starting port-forwards (killing stale ones first)..."
    pkill -f "port-forward svc/timescaledb" 2>/dev/null || true
    pkill -f "port-forward svc/garage" 2>/dev/null || true
    kubectl --context rpi5-server -n iot port-forward svc/timescaledb 5432:5432 &
    kubectl --context default -n iot port-forward svc/garage 9000:3900 &
    sleep 2
    @echo "Port-forwards ready."

# Train the ml-analyst bundle. `just train --no-upload` trains and reports without
# writing to cold storage.
train *args:
    #!/usr/bin/env sh
    # Ensure port-forwards are running before executing (use: just port-forward)
    cd ml && uv run python -m ml.run_training {{args}}

build-deploy app: (build app) (push app) (deploy app)

logs app:
    kubectl -n iot logs -f -l app={{app}}

status:
    kubectl -n iot get pods,svc,pvc

# Install the git hooks from .pre-commit-config.yaml. Run once per clone; the
# config is version-controlled but the hook it writes into .git/hooks is not.
hooks:
    uv run pre-commit install
    @echo "pre-commit installed — 'just typecheck' now runs on every commit."

# Type-check every service. Pyright is the single authority — PyCharm's own type
# inspections are off (see .idea/inspectionProfiles/Project_Default.xml), so this
# is the only thing that decides whether the types are right. Config and scope
# live in [tool.pyright] in pyproject.toml. Version is pinned: a pyright upgrade
# can add rules and turn a green tree red.
typecheck app="":
    #!/usr/bin/env sh
    if [ -n "{{app}}" ]; then
        uvx pyright@1.1.411 ./{{app}}
    else
        uvx pyright@1.1.411
    fi

# Run the offline HC3 scene harnesses (fibaro/tests/). Needs a local `lua`
# (brew install lua). These run the scenes against stubbed fibaro/api tables and
# a fake clock — they catch logic regressions, not Lua 5.3-vs-5.5 differences.
# See fibaro/tests/README.md.
test-lua:
    #!/usr/bin/env sh
    set -e
    command -v lua >/dev/null || { echo "lua not found — brew install lua"; exit 1; }
    for harness in fibaro/tests/*_harness.lua; do
        echo "── $harness"
        lua "$harness"
    done

# Compare the gitignored local secret files against the live `iot-secrets`, side by
# side. Both k8s/secrets.yaml and ml/.env have silently rotted to dead credentials
# before (see CLAUDE.md § Key Design Decisions) — grep cannot catch it, because the
# files are gitignored and the stale values are still syntactically valid.
#
# Report-only: prints to the terminal, writes nothing, changes nothing. Verdicts are
# computed on the FULL values; long values are truncated for display only, so a
# `match` is never an artifact of truncation.
#
# ml/.env is compared on STORAGE_* + POSTGRES_USER/PASSWORD/DB only. Its
# POSTGRES_HOST/PORT are deliberately different (LAN NodePort vs in-cluster DNS).
# Diff local secret files against the live iot-secrets, side by side (report-only)
check-secrets context="rpi5-server":
    #!/usr/bin/env sh
    uv run --quiet --with pyyaml python - "{{context}}" <<'PY'
    import base64, json, os, shutil, subprocess, sys
    import yaml

    ctx = sys.argv[1]
    tty = sys.stdout.isatty()
    def c(code, s): return f"\033[{code}m{s}\033[0m" if tty else s
    GREEN, RED, YELLOW, DIM, BOLD = "32", "31", "33", "2", "1"

    out = subprocess.run(
        ["kubectl", "--context", ctx, "-n", "iot", "get", "secret", "iot-secrets", "-o", "json"],
        capture_output=True, text=True,
    )
    if out.returncode:
        print(c(RED, f"cannot read iot-secrets from context '{ctx}':"), out.stderr.strip())
        sys.exit(1)
    live = {k: base64.b64decode(v).decode("utf-8", "replace")
            for k, v in json.loads(out.stdout).get("data", {}).items()}

    def load_yaml(path):
        with open(path) as fh:
            doc = yaml.safe_load(fh) or {}
        merged = dict(doc.get("data") or {})
        merged.update({k: str(v) for k, v in (doc.get("stringData") or {}).items()})
        return merged

    def load_env(path):
        vals = {}
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                vals[k.strip()] = v.strip()
        return vals

    ML_KEYS = lambda k: k.startswith("STORAGE_") or k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    sources = [("k8s/secrets.yaml", load_yaml, lambda k: True),
               ("ml/.env", load_env, ML_KEYS)]

    width = shutil.get_terminal_size((120, 24)).columns
    keyw = 26
    colw = max(14, (width - keyw - 14) // 2)
    def fit(s):
        s = s.replace("\n", "\\n")
        return s if len(s) <= colw else s[: colw - 1] + "…"

    total_diff = 0
    for path, loader, keep in sources:
        print()
        if not os.path.exists(path):
            print(c(YELLOW, f"{path} — not present, skipped"))
            continue
        local = {k: v for k, v in loader(path).items() if keep(k)}
        scoped = {k: v for k, v in live.items() if keep(k)}
        print(c(BOLD, f"{path}  vs  iot-secrets @ {ctx}"))
        print(c(DIM, f"{'KEY':<{keyw}} {'LOCAL':<{colw}} {'LIVE':<{colw}} VERDICT"))
        for key in sorted(set(local) | set(scoped)):
            lv, rv = local.get(key), scoped.get(key)
            if lv is None:
                verdict, colour = "live only", YELLOW
            elif rv is None:
                verdict, colour = "local only", YELLOW
            elif lv == rv:
                verdict, colour = "match", GREEN
            else:
                verdict, colour = "DIFFERS", RED
                total_diff += 1
            print(f"{key:<{keyw}} {fit(lv or '—'):<{colw}} {fit(rv or '—'):<{colw}} {c(colour, verdict)}")

    print()
    print(c(RED if total_diff else GREEN,
            f"{total_diff} value(s) differ" if total_diff else "all shared keys match"))
    print(c(DIM, "report only — nothing was written or applied"))
    PY

# Re-run after every re-pair or OTA: both reset the device's configured_reportings
# to Z2M's converter defaults. Details in ingester/README.md § Migrating a plug.
# Apply the platform's Zigbee reporting intervals to a Sonoff plug
configure-plug name:
    ./ingester/tools/configure_plug.sh {{name}}

# Install/update the cPanel A-record updater on the Asus router (router-ddns/README.md).
# Never touches the token or last_ip; /bin/sh is explicit because `sh` on the router is not a shell.
deploy-router-ddns: _docker-up
    #!/usr/bin/env bash
    set -euo pipefail
    R="ssh -p 2222 admin@192.168.0.1"
    D=/jffs/addons/cpanel-ddns
    $R "mkdir -p $D"
    for f in cpanel-ddns.sh rearm.sh config; do $R "cat > $D/$f" < router-ddns/$f; done
    $R "chmod 700 $D; chmod 755 $D/*.sh; chmod 644 $D/config; umask 077; touch $D/token; chmod 600 $D/token; \
        cru a cpanel-ddns '*/30 * * * * $D/cpanel-ddns.sh'; cru l | grep cpanel-ddns"
    # The Pi re-arms that cron after a router reboot; replace only our own lines in its crontab.
    { ssh rpi5 'crontab -l 2>/dev/null' | grep -v -e router_rearm -e '^# router-ddns' -e '^# The key' || true; cat router-ddns/rpi5.crontab; } | ssh rpi5 'crontab -'
    ssh rpi5 'crontab -l' | grep router_rearm

destroy:
    kubectl delete namespace iot

all action:
    for app in api archiver ingester mosquitto midea-bridge tado-local weather-bridge llm-analyst ml-analyst mailer; do just {{action}} $app; done
