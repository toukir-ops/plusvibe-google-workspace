# plusvibe-gw — connect Google Workspace mailboxes to PlusVibe.ai

API automation for attaching Google Workspace mailboxes to a
[PlusVibe.ai](https://plusvibe.ai) workspace: discovery, capacity and duplicate
checks, OAuth consent, verification, and post-connect sending settings — as a
CLI and as an importable Python package.

## Read this first: what can and cannot be automated

Connecting a Google mailbox to PlusVibe always ends in a **Google OAuth consent
screen**. There is no server-to-server endpoint that attaches a Google mailbox
from an API key alone, because Google itself requires a browser sign-in that
grants `https://mail.google.com` to PlusVibe's OAuth client.

What PlusVibe does publish is `POST /webhook/partner-google-oauth-url`, which
mints that consent URL programmatically. It carries three conditions:

1. it lives on the **Email Infra Provider partner API**, and needs a
   `provider_id` that PlusVibe issues to partners (`support@plusvibe.ai`);
2. it authenticates with a PlusVibe **login email + password** in addition to
   the `x-api-key`; and
3. PlusVibe's own docs state that *"Infrastructure provider is required to have
   its own browser automation"* — the tool that walks the consent URL is yours
   to bring.

So this project automates **everything around** the consent click, and gives you
three ways to handle the click itself:

| Mode | Consent step | Mailbox passwords needed | Use when |
| --- | --- | --- | --- |
| `manual` (default) | tool prints/records a per-mailbox consent URL; a person opens it | none | safest; good for a handful of mailboxes or when the mailbox owners sign in themselves |
| `assisted` | opens a real browser at the URL and waits for a human | none | bulk onboarding with an operator at the keyboard |
| `automated` | Playwright drives Google sign-in end to end | yes (+ TOTP secret if 2SV is on) | large domains whose mailbox credentials you control |

`automated` is opt-in on purpose. Google's sign-in flow changes often and
resists scripted logins; mailboxes with a security key or push-based 2SV cannot
be automated at all. Every failure there degrades to `pending_consent` with the
URL preserved, so nothing is lost — you finish those by hand.

Without a `provider_id`, `connect` still runs: it does the preflight, dedupe and
capacity work, and reports which mailboxes a human needs to add from
**Settings → Email Accounts → Connect Google** in the PlusVibe app.

There is also a genuinely browserless fallback — `smtp-import`, which uses
`/account/bulk-add-regular-accounts` with per-mailbox Google **app passwords**.
PlusVibe documents that endpoint as being for *non-Google / non-Microsoft*
accounts, so it may reject your addresses; treat it as an escape hatch, not the
happy path. See [SMTP fallback](#smtp-fallback).

## What it does

```
preflight  →  discover  →  plan  →  connect  →  verify  →  configure
```

- **preflight** — validates the API key, confirms the key can reach the target
  workspace, reads how many mailboxes are already connected and how many the
  subscription still allows.
- **discover** — enumerates mailboxes from the Google Workspace Admin SDK
  Directory API (service account with domain-wide delegation) or from a CSV.
- **plan** — drops mailboxes that are already connected here, connected in
  another PlusVibe workspace, suspended in Google, or beyond the plan limit —
  before spending a single OAuth round trip.
- **connect** — mints the consent URL per mailbox, runs the chosen consent
  strategy, then polls `/account/list` until the account actually appears.
- **verify** — reports live status and warmup status per mailbox.
- **configure** — applies daily limit, sending interval, warmup, and an optional
  tag to everything the run connected.

Runs are **idempotent and resumable**: state is written after every mailbox, so
a re-run skips what already succeeded and an interrupted run picks up where it
stopped.

## Install

```bash
pip install -e .                 # core (CLI + PlusVibe clients)
pip install -e ".[google]"       # + Directory API discovery
pip install -e ".[browser]"      # + Playwright/TOTP for automated consent
playwright install chromium      # only for --mode automated
```

Python 3.10+.

## Configure

Copy `.env.example` to `.env` and fill in what applies:

```bash
PLUSVIBE_API_KEY=...          # app.plusvibe.ai → Settings → API access (Business plan)
PLUSVIBE_WORKSPACE_ID=...     # `plusvibe-gw workspaces` lists them

# Only for the automated consent flow (partner API):
PLUSVIBE_PROVIDER_ID=...      # issued by PlusVibe
PLUSVIBE_LOGIN_EMAIL=...
PLUSVIBE_LOGIN_PASSWORD=...

# Only for Directory API discovery:
GOOGLE_SERVICE_ACCOUNT_FILE=./service-account.json
GOOGLE_ADMIN_SUBJECT=admin@acme.com
GOOGLE_WORKSPACE_DOMAIN=acme.com
```

Non-secret run settings (daily limits, ramp-up, warmup) go in a JSON config —
see `examples/config.example.json` — passed with `--config`.

Secrets are read from the environment only, never written to state or reports;
`http.redact()` blanks credential-bearing keys before anything is logged.

## Use

```bash
# 0. which workspaces can this key see?
plusvibe-gw workspaces

# 1. is the workspace ready, and how many slots are left?
plusvibe-gw preflight

# 2. what would a run do? (no changes)
plusvibe-gw plan --from-directory --domain acme.com --org-unit /Sales

# 3. pilot on two mailboxes, operator completes consent in a real browser
plusvibe-gw connect --from-csv examples/mailboxes.example.csv \
                    --mode assisted --limit 2 --tag "Google Workspace" \
                    --report runs/pilot.json

# 4. the rest of the domain
plusvibe-gw connect --from-directory --domain acme.com --mode assisted \
                    --tag "Google Workspace" --report runs/rollout.json

# 5. confirm, and check the sending domains are set up
plusvibe-gw verify
plusvibe-gw dns-check
```

`connect --report` writes both `runs/rollout.json` and `runs/rollout.md`. The
Markdown report lists every mailbox with its outcome, any consent URLs still
outstanding, and the Google OAuth client ID to allowlist (below).

Progress at any time:

```bash
plusvibe-gw status
```

### Google Admin console allowlisting

If your Workspace restricts third-party app access, users cannot grant consent
until PlusVibe's OAuth client is trusted. The client ID comes back with the
first consent URL and is printed in the run report. Allowlist it at:

> Admin console → Security → Access and data control → API controls →
> Manage Third-Party App Access → Configure new app → OAuth App Name Or Client
> ID → paste the client ID → mark Trusted for the relevant OUs.

Do this before a bulk run; otherwise every mailbox lands in `pending_consent`.

### Directory API access

Discovery needs a service account with domain-wide delegation, authorised in
Admin console → Security → Access and data control → API controls → Domain-wide
delegation for the scope:

```
https://www.googleapis.com/auth/admin.directory.user.readonly
```

`GOOGLE_ADMIN_SUBJECT` is the admin the service account impersonates. Prefer
`--from-csv` if you would rather not grant Directory access.

### SMTP fallback

For mailboxes that cannot go through OAuth, and where you hold a Google **app
password** per mailbox:

```bash
plusvibe-gw smtp-import --from-csv examples/mailboxes-smtp.example.csv --dry-run
plusvibe-gw smtp-import --from-csv examples/mailboxes-smtp.example.csv
```

Uses `imap.gmail.com:993` + `smtp.gmail.com:465`; `--relay` switches sending to
`smtp-relay.gmail.com:587`. PlusVibe accepts this request asynchronously and
emails the per-account outcome to the account owner, so follow it with
`plusvibe-gw verify` a few minutes later. App passwords require 2-Step
Verification on the account and must be permitted by your Workspace policy.

## As a library

```python
from plusvibe_gw import Orchestrator, Settings
from plusvibe_gw.google_directory import discover_from_csv

settings = Settings.from_env()
orchestrator = Orchestrator(settings)

preflight = orchestrator.preflight()
todo, settled = orchestrator.plan(discover_from_csv("mailboxes.csv"), preflight)
results = orchestrator.connect(todo)
orchestrator.configure([r.email for r in results if r.status == "connected"], tag="Google Workspace")
```

`PlusVibeClient` and `PartnerClient` are usable on their own if you only want
typed access to the API.

## PlusVibe API surface used

Base URLs: `https://api.plusvibe.ai/api/v1` (user API, `x-api-key` header) and
`https://api.plusvibe.ai/v1` (partner API). Rate limit: 5 requests/second,
enforced locally by a token bucket that charges heavy endpoints double, with
bounded jittered retries on 429/5xx.

| Purpose | Endpoint |
| --- | --- |
| Validate key, list workspaces | `GET /authenticate` |
| List / page email accounts | `GET /account/list` |
| Per-account status | `GET /account/status` |
| SPF / DKIM / DMARC check | `POST /account/test/vitals` |
| Apply limits in bulk | `POST /account/bulk-update` |
| Warmup on / off | `POST /account/warmup/enable`, `/account/warmup/pause` |
| Tagging | `GET /tags/list`, `POST /tags/create`, `POST /account/bulk-assign-tags` |
| SMTP/IMAP bulk add | `POST /account/bulk-add-regular-accounts` |
| Partner: capacity + duplicate check | `GET /webhook/partner-check-email-account` |
| Partner: mint Google consent URL | `POST /webhook/partner-google-oauth-url` |
| Partner: list workspaces | `POST /webhook/partner-list-workspace` |

Reference: <https://developer.plusvibe.ai> (machine-readable index at
`https://developer.plusvibe.ai/llms.txt`).

## Development

```bash
pip install -e ".[dev]"
pytest -q
```

The suite runs entirely against fake transports — no network, no credentials.

## Notes and limits

- The consent URL is minted per request and is short-lived; complete it
  promptly or re-run `connect` for the mailboxes still `pending_consent`.
- PlusVibe writes a newly consented account asynchronously, so `connect` polls
  `/account/list` for up to `--verify-timeout` seconds (default 90) before
  reporting `pending_consent`.
- A mailbox already connected in a *different* PlusVibe workspace is skipped
  rather than moved — use the workspace-move endpoint in the PlusVibe app.
- `automated` consent is best effort against a login page Google changes often.
  Expect to finish a tail of mailboxes with `assisted` or `manual`.
- Automate only mailboxes in a Workspace you administer and are authorised to
  connect.

## License

MIT
