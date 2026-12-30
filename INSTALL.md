# Installing DrG Space

For a new installation, decide how you will open Space and where the database will live **before the first start**. The default runs on the same machine as your browser and uses encrypted SQLite. If you already have data or an `.env`, go to [Existing installations](#existing-installations).

## 1. Get the code

You need Git, Bash, Python 3 for the generator, Docker Engine with Docker Compose v2 or newer and persistent storage for Docker volumes. The generator uses only the Python standard library. The Docker build installs the application runtime and builds the web client.

```sh
git clone https://github.com/DrGsan/drg-space.git
cd drg-space
```

Run all commands below from the checkout, beside `compose.yaml`.

## 2. Generate the installation files

```sh
python3 scripts/init-env.py
```

This creates two local files.

- `.env` contains the complete [configuration template](.env.example), a new application secret, a setup token, an independent encryption key and separate PostgreSQL passwords. Only the file owner can read or write it (mode `0600`).
- `setup.bash` runs Docker Compose from this directory. It contains no installation secrets. Compose reads `.env` directly on each command.

The generator leaves existing files intact. Keep an encrypted backup of `.env`. Losing the encryption key can make your data unreadable. Never commit the file or send it to support.

## 3. Choose your configuration

For local SQLite at [http://localhost:8000](http://localhost:8000), **skip to step 4**. For other setups, edit `.env` now. Replace existing values and uncomment the settings you use. Keep one active line per variable.

### Local access on another port

To use [http://localhost:8010](http://localhost:8010), change one line in the generated file.

```dotenv
DRG_SPACE_PORT=8010
```

The generated `PUBLIC_URL=http://localhost:${DRG_SPACE_PORT:-8000}` follows the port automatically. An older file with a literal URL needs `PUBLIC_URL=http://localhost:8010` too. Docker binds to `127.0.0.1` on the host. Gunicorn, the container health check and other services on the Docker network keep using port `8000`.

If Docker runs on a remote server, you can reach this loopback binding through an SSH tunnel. Run this on your computer, replacing the SSH destination and using your chosen port on both sides. Leave the session open.

```sh
ssh -N -L 8010:127.0.0.1:8010 user@example-server
```

### Bundled PostgreSQL

Use the generated passwords and leave `DATABASE_URL` empty. Enable the supplied PostgreSQL file by adding this line to `.env`.

```dotenv
COMPOSE_FILE=compose.yaml:compose.postgres.yaml
```

The overlay supplies the connection URL, starts PostgreSQL and initializes the application role and schema on a new database volume. New installations use `drg_site`. For an existing external PostgreSQL server, follow [Storage and encryption](docs/data-storage.md) and omit the bundled database file.

### Public HTTPS with the bundled Caddy proxy

Point your domain's DNS to this server and make TCP ports 80 and 443 available to Caddy. Substitute your own hostname in both settings.

```dotenv
PUBLIC_URL=https://notes.example.com
SITE_DOMAIN=notes.example.com
COMPOSE_FILE=compose.yaml:compose.production.yaml
```

For **PostgreSQL and Caddy together**, use the same domain settings and replace the `COMPOSE_FILE` line with the complete list.

```dotenv
COMPOSE_FILE=compose.yaml:compose.postgres.yaml:compose.production.yaml
```

The bundled proxy uses `MAX_FILE_SIZE_MB` (default 10240 MiB) for Drive uploads, shared folder uploads and file replacements. Full backup restores use `ARCHIVE_MAX_GB` (default 50 GiB) plus the encrypted archive framing. The separate 512 MiB limit on database metadata does not cap the full backup. After changing either setting, run `docker compose up -d --wait` with the same Compose files to update both services.

### Public HTTPS with an existing reverse proxy

If you run the supplied `Caddyfile` without the Compose overlay, pass the same `MAX_FILE_SIZE_MB` to Caddy and Space. For a custom `ARCHIVE_MAX_GB` value of `N` GiB, set `CADDY_RESTORE_MAX_BYTES` on Caddy to `N * 1073741824 + (N * 1024 + 2) * 64 + 128` bytes. The default is 53690368256 bytes for 50 GiB. Reload Caddy after changing its environment.

Set `PUBLIC_URL=https://notes.example.com` to the address visitors use. Keep your database choice and omit `compose.production.yaml`. A proxy running on the host can forward to `http://127.0.0.1:8000` or the selected host port. A proxy on a shared Docker network can use `http://app:8000`. Loopback inside a separate proxy container points to that container.

Configure TLS, WebSocket upgrades and forwarded headers as described in [Existing HTTPS reverse proxy](docs/nginx-public.md). Set `TRUSTED_PROXIES` only to the actual proxy addresses. A [Cloudflare Tunnel](docs/cloudflare-tunnel.md) is another option.

### Combining Compose files

Choose one public entry point per installation. The bundled Caddy and Cloudflare configurations use the same private subnet and cannot be enabled together as supplied.

With no `COMPOSE_FILE` or `-f` flags, Compose discovers `compose.yaml` and an optional local `compose.override.yaml`. An explicit list must include **every** required file in order, starting with `compose.yaml`. Include any local override last. A local override is optional and is never generated automatically. See [the port override example](#using-a-local-port-override).

The examples use the Linux and macOS path separator `:`. For Windows Compose use `;`. Settings exported in your shell can override `.env`. Check that the selected project, files and port belong to this installation.

## 4. Start and check the services

```sh
bash setup.bash start
bash setup.bash status
docker compose --env-file .env exec -T app python - < scripts/wait-ready.py
```

The first command builds the application, starts the selected services and waits for health checks. The first build can take several minutes. Expect `app` to be `healthy` and its published port to match your choice. Bundled PostgreSQL should also be `healthy`. The last command checks database readiness inside the container, regardless of the published port.

Compose waits for the app's `/api/health` liveness check. A healthy process may still return HTTP 503 from `/api/ready` while the database is busy or storage maintenance is running. The [readiness probe](scripts/wait-ready.py) retries HTTP 503 and connection errors for up to 60 seconds. Proceed when it reports a successful database read. If it exits with an error, inspect the application and database logs before retrying the probe. Do not rerun an update solely because the probe timed out.

```sh
docker compose logs --tail=50 app
```

## 5. Create the first owner

1. Open [http://localhost:8000](http://localhost:8000) or the exact `PUBLIC_URL` you selected.
2. Open `.env` privately on the server. Copy only the value of `SETUP_TOKEN` into the first-account form.
3. Choose an owner login and a unique password. Finish two-factor authentication with your authenticator app.
4. Save the recovery codes outside Space and confirm that you have saved them.

If the browser reports `403 Origin rejected`, compare its address bar with `PUBLIC_URL`. The **scheme, hostname and port** must match. For example, `http://127.0.0.1:8010` and `http://localhost:8010` are different origins. A public HTTPS origin normally omits port 443 even when the proxy uses port 8010 upstream. Leave out paths and query strings. After correcting `.env`, run `bash setup.bash start` to apply it and reopen the correct address.

## Managing the installation

| Command | Effect |
| --- | --- |
| `bash setup.bash start` | Builds and starts the selected services, applies changed settings and waits for container health checks. |
| `bash setup.bash status` | Shows services, including stopped containers, health and published ports. |
| `bash setup.bash stop` | Stops the selected services while retaining containers and volumes. |
| `bash setup.bash restart` | Restarts existing containers with their current settings. Use `start` after editing `.env`. |
| `bash setup.bash update` | Rebuilds and starts the release already checked out in this directory. |
| `bash setup.bash help` | Lists commands without starting any services. |

Before upgrading, read [Updates](docs/updates.md) for version-specific steps and [back up your data](docs/admin-backups.md). The helper leaves Git alone. For an installation tracking a release branch, an ordinary update on that branch uses these commands if the release needs no special steps.

```sh
git pull --ff-only
bash setup.bash update
bash setup.bash status
docker compose --env-file .env exec -T app python - < scripts/wait-ready.py
```

## Existing installations

Keep your working `.env`, encryption keys, database credentials and schema, storage prefixes, volumes and existing overlay files. Switching database engines requires a planned data transfer. Never use `docker compose down -v` during an update.

If you already have `.env`, create just the missing helper.

```sh
python3 scripts/init-env.py --setup-only
```

Before using the helper, reproduce any previous `-p` and `-f` selections in your existing `.env`. For example, an installation using project `drg-space` with PostgreSQL and a local override would use these two lines.

```dotenv
COMPOSE_PROJECT_NAME=drg-space
COMPOSE_FILE=compose.yaml:compose.postgres.yaml:compose.override.yaml
```

Use your actual project name and ordered file list. Check the configuration with `docker compose config --quiet` and compare `bash setup.bash status` with your existing containers before starting anything. If your deployment needs additional custom CLI options, keep using the original Compose commands with those options.

The default project is `drg-space`, with container `drg-space-app` and image `drg-space:local`. Before renaming an older `drg-site` project, follow the [volume pinning and rename procedure](docs/updates.md#502-runtime-name-transition). Changing a project name can select a different set of volumes.

## Using a local port override

Most installations need only `DRG_SPACE_PORT`. If you maintain a local override, you can replace the port mapping without editing the tracked `compose.yaml`. This example requires Docker Compose with `!override` support. The tag replaces the ports list so Docker publishes just one web port.

In the checkout beside `compose.yaml`, **create this file only if it is missing**. The command refuses to overwrite an existing regular file. If you already have an override, merge the `ports` entry into its `services.app` section and preserve the other settings.

```sh
(
  set -C
  cat > compose.override.yaml <<'YAML'
services:
  app:
    ports: !override ["127.0.0.1:8010:8000"]
YAML
)
```

Here `127.0.0.1` limits access to the Docker host, `8010` is the published port and `8000` is the port inside the container. This fixed mapping takes precedence over `DRG_SPACE_PORT`. For direct local access, set `PUBLIC_URL=http://localhost:8010` explicitly in `.env`. Behind a proxy, keep the exact external HTTPS origin and point the proxy at the new host port if it uses that binding.

With explicit Compose options, keep the same project and all selected files on each command. For PostgreSQL with this override, validate the configuration and **build and start a fresh installation** as follows.

```sh
docker compose -p drg-space -f compose.yaml -f compose.postgres.yaml -f compose.override.yaml config --quiet
docker compose -p drg-space -f compose.yaml -f compose.postgres.yaml -f compose.override.yaml up -d --build --wait
docker compose -p drg-space -f compose.yaml -f compose.postgres.yaml -f compose.override.yaml exec -T app python - < scripts/wait-ready.py
docker compose -p drg-space -f compose.yaml -f compose.postgres.yaml -f compose.override.yaml port app 8000
```

Expect `127.0.0.1:8010`. For an **already built image with running dependencies**, apply just the app changes using the following command.

```sh
docker compose -p drg-space -f compose.yaml -f compose.postgres.yaml -f compose.override.yaml up -d --no-build --no-deps --wait app
docker compose -p drg-space -f compose.yaml -f compose.postgres.yaml -f compose.override.yaml exec -T app python - < scripts/wait-ready.py
```

For SQLite omit `-f compose.postgres.yaml`. Insert any other required files, such as `-f compose.production.yaml`, before `-f compose.override.yaml` on every command. With the helper, save this same order in `COMPOSE_FILE` as shown under [Existing installations](#existing-installations).

## Development without Docker

Use Python 3.15 and Node.js 26. Follow the [development instructions](README.md#development-and-checks) to install dependencies and build the web client. Generate `.env` and launch `.venv/bin/gunicorn --config gunicorn.conf.py app.main:app`. Gunicorn loads `.env` and listens on port 8000. `DRG_SPACE_PORT` controls only Docker's published port. For direct local development, set `PUBLIC_URL=http://localhost:8000` explicitly if you changed or cleared the Docker port. A different public address must match the browser origin.

Gunicorn's ASGI worker serves HTTP and WebSockets on the same port. `GUNICORN_WORKERS` selects process count and `GUNICORN_THREADS` bounds each worker's Flask HTTP pool. Keep the supplied [worker configuration](docs/production-workers.md) for the application lifecycle and socket limits.
