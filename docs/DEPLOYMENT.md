# Deploy and maintain Apicius

## Configuration

Copy [.env.example](../.env.example) into `.env` and restrict file access
to your operator account before pasting secrets. On PowerShell, in a new
checkout:

```powershell
Copy-Item .env.example .env
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls .env /inheritance:r /grant:r "${account}:(F)"
python scripts/generate_secrets.py
```

Use distinct generated credentials for every installation.

| Variables | Purpose |
| --- | --- |
| `SECRET_KEY` | Signs or hashes authentication material. Retain it across updates. Changing it invalidates existing sign-in grants and sessions. |
| `POSTGRES_PASSWORD`, `POSTGRES_ADMIN_PASSWORD` | Distinct database credentials. Compose gives the app a database-owner role without cluster superuser rights. Use the generated URL-safe passwords. |
| `APP_ENV`, `APP_BASE_URL`, `APP_ALLOWED_HOSTS`, `WEB_PORT`, `APP_TIMEZONE` | Set the deployment mode, external browser URL, allowed hostnames, loopback listener port, and IANA timezone. |
| `TRUST_PROXY_HEADERS`, `FORWARDED_ALLOW_IPS` | Enable forwarded headers for a trusted reverse proxy and identify its exact connection address. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME`, `ADMIN_TELEGRAM_USER_IDS`, `ALLOWED_TELEGRAM_USER_IDS` | Bot credentials and comma-separated numeric account IDs. Admin IDs are automatically allowed. |
| `TELEGRAM_UPDATE_MODE`, `TELEGRAM_WEBHOOK_URL`, `TELEGRAM_WEBHOOK_SECRET` | Use polling by default. Webhooks require an HTTPS callback on the app hostname and a generated secret. |
| `TELEGRAM_PRIVATE_CHANNEL_ID` | Optional channel for manual publishing. Give the bot posting permission in the destination channel. |
| `LOGIN_CODE_TTL_SECONDS`, `WEB_SESSION_TTL_DAYS`, `LOGIN_RATE_LIMIT_*`, `AUTH_CLEANUP_RETENTION_DAYS`, `TELEGRAM_SESSION_TTL_HOURS`, `TELEGRAM_JOB_RETENTION_DAYS`, `TELEGRAM_INBOX_CONCURRENCY` | Authentication, delivery and maintenance tuning. Start with the defaults. |
| `BACKUP_RETENTION_DAYS`, `BACKUP_INTERVAL_SECONDS` | Scheduled backup retention and frequency. The defaults are 30 days and 24 hours. |
| `LOG_LEVEL`, `WEB_ACCESS_LOG_PATH`, `FRONTEND_ENGINE` | Log verbosity, optional access log path, and web renderer. Leave file logging disabled unless you mount a private writable directory. |
| `BOOTSTRAP_SEEDS` | Set to false while restoring a backup or running an intentionally empty catalogue. |
| `DATABASE_URL`, `UPLOAD_DIR` | Compose sets these automatically. In a native install, use a PostgreSQL SQLAlchemy URL and a private writable upload directory. |
| `GEMINI_*`, `FOOD_REVIEW_*`, `ENABLE_OPEN_FOOD_FACTS_SEARCH`, `OPEN_FOOD_FACTS_USER_AGENT`, `ENABLE_USDA_SEARCH`, `USDA_API_KEY`, `EXTERNAL_FOOD_SEARCH_LIMIT`, `FATSECRET_*`, `ENABLE_FATSECRET_*` | Optional provider controls. See [integrations](INTEGRATIONS.md). |

Editing the database passwords in `.env` changes Compose configuration only.
PostgreSQL initializes the stored roles once. Rotate stored role passwords inside
PostgreSQL with the administrator account and coordinate the change with service restarts.

## Telegram setup

1. Use [BotFather](https://core.telegram.org/bots/features#botfather) to create the
   bot and get its username and token. Store the token only in your private configuration.
2. To learn your numeric account ID, send `/start` to the new bot before starting
   the worker. Query `getUpdates` from a trusted local shell using this clipboard prompt.
   It accesses Telegram directly and prints only sender IDs from pending messages.

   ```sh
   python3 - <<'PY'
   import getpass
   import json
   from urllib.request import urlopen

   token = getpass.getpass("Bot token: ")
   try:
       with urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=10) as response:
           updates = json.load(response)["result"]
   except (OSError, ValueError, KeyError):
       raise SystemExit("Could not read bot updates. Check the token and delivery mode.") from None
   ids = {update.get("message", {}).get("from", {}).get("id") for update in updates}
   print(*(sorted(value for value in ids if isinstance(value, int))), sep="\n")
   PY
   ```

3. Add your ID to `ADMIN_TELEGRAM_USER_IDS`. For other household accounts,
   add their IDs to `ALLOWED_TELEGRAM_USER_IDS` and assign roles in web administration.
   Changing the admin bootstrap list does not change the role of existing accounts.
4. Start the `telegram` profile. In a private chat with the bot, try `/login`.
   Keep one running update consumer per bot token. Treat the login link like a password.

## HTTPS deployments

Use Docker Engine 28.0 or newer for loopback-only publication. See the
[Docker port publishing documentation](https://docs.docker.com/engine/network/port-publishing/).
Keep the application on the loopback port and put a TLS reverse proxy in front
of it. Set these values in `.env` using your own hostname.

```dotenv
APP_ENV=production
APP_BASE_URL=https://recipes.example.com
APP_ALLOWED_HOSTS=recipes.example.com
```

With this example, the app allows `recipes.example.com`, `localhost`, and
`127.0.0.1`. The two loopback hosts are added automatically. The Compose
health check uses `127.0.0.1` to request `/ready` from inside the app container.
Enable
`TRUST_PROXY_HEADERS=true`, set `FORWARDED_ALLOW_IPS` to the proxy peer visible
from the app container, and configure the proxy to replace client-supplied
forwarding headers. Production mode requires these settings, Telegram credentials,
an allowlist, and a strong application secret. Prefer keeping the service within
your household network or VPN when using polling. PostgreSQL has no host port.

Polling requires only outbound Telegram access. For webhook mode, use a
Telegram-reachable HTTPS URL ending in `/telegram/webhook`, set
`TELEGRAM_UPDATE_MODE=webhook` and `TELEGRAM_WEBHOOK_SECRET`, and restart app
and bot. Telegram updates enter the durable database queue before the worker
handles them. Remove the webhook before switching back to polling. Avoid dropping
pending updates unless discarding them is intended.

## Backup and restore

Enable the optional backup service. It creates a custom PostgreSQL dump, an
uploads archive and SHA-256 checksums at startup and on its configured interval.

```sh
docker compose --profile backups up -d backup
docker compose --profile backups logs --tail=20 backup
mkdir -p backups
docker compose --profile backups cp backup:/backups/. ./backups/
```

Keep matching timestamps together and store a private off-host copy of the
three files and deployment configuration. A scheduled dump and uploads archive
are captured sequentially. For a coordinated backup, stop all writers and run a
one-off backup against PostgreSQL and the uploads volume.

```sh
docker compose --profile telegram --profile backups stop app bot maintenance backup
docker compose --profile backups run --rm --no-deps -e BACKUP_ONCE=true backup
docker compose start app maintenance
```

Start the bot and backup service separately if they were running before the backup.

Choose a complete timestamp and verify the checksum from the backup directory with
`sha256sum -c family-kbju-<timestamp>-SHA256SUMS.txt`. Restore into a new project
and fresh volumes first. Use a separate directory with its own `.env`, a free
`WEB_PORT`, `BOOTSTRAP_SEEDS=false` and providers disabled. Keep the Telegram profile stopped while verifying.

```sh
docker compose -p apicius-restore up -d --build --wait postgres
docker compose -p apicius-restore exec -T postgres pg_restore \
  --exit-on-error --single-transaction --no-owner --role=kbju -U postgres -d kbju < backup.dump
docker compose -p apicius-restore build app
docker compose -p apicius-restore run --rm --no-deps -T --entrypoint tar app \
  -xzf - -C /app/data/uploads < uploads.tar.gz
docker compose -p apicius-restore up -d --build --wait
docker compose -p apicius-restore exec -T postgres psql -U postgres -d kbju \
  -c 'SELECT count(*) FROM food_items; SELECT count(*) FROM recipe_versions;'
docker compose -p apicius-restore exec -T app sh -c 'find /app/data/uploads -type f | wc -l'
```

Here `backup.dump` and `uploads.tar.gz` stand for the verified files.
Start with the same application release and PostgreSQL major version used to capture the backup. Compare restored record and upload counts with the source instance. If you need
an authenticated check, configure a separate test bot and allowlist; keep the
production bot token out of the restore project. Keep all backups
private. The admin site's household JSON export is useful for inspecting recipe
and food data. Use the PostgreSQL dump and uploads archive for a complete restore.

## Starter foods

Compose initializes the starter catalogue once and preserves existing foods on
startup. Keep `BOOTSTRAP_SEEDS=false` on restore to preserve intentionally empty catalogues. To deliberately reload the shipped catalogue, run
`docker compose exec app python -m app.seeds.load`. This refresh updates
seed-sourced rows and adds missing starter rows. Back up first if you have edited
seed-sourced foods.

## Update and troubleshoot

- Make a coordinated backup and keep the old application revision. Review the
  changelog, check out the approved release tag, and rerun the quick-start
  Compose command with the same profiles, project name and `.env`.
- For OS patch rebuilds, use `docker compose --profile telegram build --no-cache`
  followed by the regular startup command. The base images are digest-pinned.
  Rebuilding applies available security updates from their distribution repositories.
- If an update changes the schema, restore the pre-update backup into a separate
  project to test a rollback. Retain the original PostgreSQL major version until
  you have planned and tested a database upgrade.
- Run `docker compose ps` and `docker compose logs --tail=100 app postgres`
  if startup fails. Check `/health` for liveness and `/ready` for database access.
- Check `docker compose --profile telegram logs --tail=100 bot` when Telegram
  stops responding. Verify the token, the account allowlist, the delivery mode
  and whether another worker is using the same token. Redact logs before sharing.
- For a local build and health check without Telegram credentials, omit the
  `telegram` profile. The login screen loads but a usable login grant requires
  an account and the bot.
- If binding fails, set a free `WEB_PORT` and update `APP_BASE_URL` to match
  for loopback use. Preserve the Compose project name to reuse the same volumes.
