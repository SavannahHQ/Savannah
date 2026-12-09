# Self-hosting Savannah

This guide runs Savannah on one Linux server with Docker, using the files in `deploy/`. Billing is off: there are no plans and every community is unlimited.

The image runs Python 3.8, the newest version Savannah's pinned dependencies support. Python 3.8 is end-of-life: the Python project no longer publishes security fixes for it. Moving to a newer Python is planned; until then, keep the rest of the image up to date as described under [Upgrades](#upgrades).

What runs, all from `deploy/compose.yml`:

| Service | What it does |
| --- | --- |
| `db` | PostgreSQL 16. Not reachable from outside the server, and not from Caddy. Savannah connects as a role that owns its database but is not a PostgreSQL administrator. |
| `web` | Savannah under gunicorn. On start it runs Django's deployment checks, applies migrations and collects the static files. |
| `scheduler` | The same image, running the periodic jobs (imports, tagging, reports) with [supercronic](https://github.com/aptible/supercronic). |
| `caddy` | The only service with open ports (80 and 443). Gets the HTTPS certificate, forwards requests to `web` and serves the static files and the published media files itself. |
| `backup` | A nightly `pg_dump` and media archive, kept on the server and, optionally, copied encrypted to S3-compatible object storage with [restic](https://restic.net). The only service that uses PostgreSQL's administrator account. |

`web` and `scheduler` run as an unprivileged user on a read-only file system, and every service runs without the Linux capabilities it does not need.

## Server requirements

- A Linux server with a public IPv4 address: 2 vCPU, 4 GB RAM and 40 GB of disk are enough for a community of tens of thousands of members. The importers and the nightly jobs are what uses the CPU.
- x86_64 (amd64) or arm64.
- Docker Engine 24 or later with the compose plugin (`docker compose version` prints 2.20 or later). Install it from [Docker's packages](https://docs.docker.com/engine/install/), not the distribution's.
- Git.
- A domain name you can add a DNS record to.
- An account with a transactional email provider (SMTP), for password resets and notification emails.

Everything below was written for Ubuntu 24.04 LTS, and works the same on any distribution Docker supports.

## Preparing an OVHcloud VPS

On an OVHcloud VPS with Ubuntu 24.04:

- **SSH keys only.** Add your public key when ordering, or later to `~/.ssh/authorized_keys` of the `ubuntu` user, and check that you can log in with it. Then set `PasswordAuthentication no`, `KbdInteractiveAuthentication no` and `PermitRootLogin no` in `/etc/ssh/sshd_config.d/00-hardening.conf`. Keep your current SSH session open, check the configuration and restart:

  ```
  sudo sshd -t && sudo systemctl restart ssh
  ```

  Log in again from a second terminal before you close the first one, so that a mistake cannot lock you out.
- **Firewall, twice.** In the OVHcloud Control Panel, enable the [Edge Network Firewall](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/dedicated-servers/firewall-network) for the server's IPv4 address. It is stateless: it does not know which packets answer a connection the server opened, and it lets through anything that no rule refuses. So the rules must allow the answers the server needs as well as the ports it serves, and end with a rule that refuses the rest. Rules are checked in order:

  | Priority | Action | Protocol | Port | Why |
  | --- | --- | --- | --- | --- |
  | 0 | Accept | TCP | established | Answers to the server's own connections (importers, email, backups) |
  | 1 | Accept | TCP | destination 22 | SSH |
  | 2 | Accept | TCP | destination 80 | HTTP, for the certificate and the redirect to HTTPS |
  | 3 | Accept | TCP | destination 443 | HTTPS |
  | 4 | Accept | UDP | destination 443 | HTTP/3 |
  | 5 | Accept | UDP | source 53 | Answers from DNS servers |
  | 6 | Accept | UDP | source 123 | Answers from time servers (NTP) |
  | 7 | Accept | ICMP | | Ping and path MTU discovery |
  | 19 | Refuse | IPv4 | | Everything else |

  This firewall filters IPv4. On the server, ufw covers IPv4 and IPv6:

  ```
  sudo ufw default deny incoming
  sudo ufw default allow outgoing
  sudo ufw allow 22/tcp
  sudo ufw allow 80/tcp
  sudo ufw allow 443
  sudo ufw enable
  ```

  Docker writes its own iptables rules for published ports and these bypass ufw. That is why `deploy/compose.yml` publishes only Caddy's ports: the database and gunicorn have no published port at all, so neither firewall needs to stop them. Do not add `ports:` to `db` or `web`.
- **Security updates.** Install them automatically:

  ```
  sudo apt install unattended-upgrades
  sudo dpkg-reconfigure --priority=low unattended-upgrades
  ```

  Ubuntu's default configuration installs security updates only. Kernel updates need a reboot; reboot in a quiet hour (the containers come back on their own, `restart: unless-stopped`).
- **Email.** Do not send mail from the VPS itself: OVHcloud blocks or rate-limits outgoing port 25 on many offers, and mail from a VPS address is likely to be treated as spam. Send through a transactional provider on port 587 (`EMAIL_USE_TLS=true`) or 465 (`EMAIL_USE_SSL=true`), and set up SPF and DKIM for the sending domain as the provider describes.
- **Backups off the server.** Create an OVHcloud Object Storage (S3-compatible) bucket and an S3 user for it, and use them for the off-site copies (see [Backups](#backups)).

## DNS

Create an `A` record (and an `AAAA` record if the server has IPv6) for the name Savannah will use, for example `savannah.example.org`, pointing at the server. Caddy can only get a certificate once the name resolves to the server and ports 80 and 443 are open, so do this first and check it with `dig +short savannah.example.org`.

## Configuration

```
git clone https://github.com/SavannahHQ/Savannah.git /opt/savannah
cd /opt/savannah/deploy
cp .env.example .env
cp app.env.example app.env
cp backup.env.example backup.env
chmod 600 .env app.env backup.env
```

The settings are in three files, so that each service sees only the secrets it needs:

| File | Holds | Read by |
| --- | --- | --- |
| `.env` | `SITE_DOMAIN`, the database name, Savannah's database role and password, PostgreSQL's administrator and password | Docker Compose, which passes each value only to the services that need it |
| `app.env` | Savannah's settings: the secret key, the site, email, connectors | `web` and `scheduler` |
| `backup.env` | Backup times, monitoring addresses, object storage keys and the backup encryption password | `backup` |

Generate every secret with Python's `secrets` module, which gives values without `$` or quotes (Compose would treat a `$` as a variable):

```
python3 -c "import secrets; print(secrets.token_urlsafe(64))"   # DJANGO_SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # each password
```

In `.env`, set `SITE_DOMAIN`, `DATABASE_PASSWORD` and `POSTGRES_ADMIN_PASSWORD`. Compose refuses to start while one of them is empty. The database and both roles are created on the first start with these values; changing them in `.env` later does not change them in PostgreSQL.

In `app.env`, at least:

- `DJANGO_SECRET_KEY`: at least 50 characters. The image does not start with an empty or shorter key.
- `DJANGO_DEBUG=false`. The image does not start `web` or the scheduler otherwise, because Savannah runs in debug mode when the variable is not set.
- `DJANGO_ALLOWED_HOSTS` (the same name as `SITE_DOMAIN`) and `SITE_ROOT` (`https://` and the name, no slash at the end).
- `SECURE_HSTS_SECONDS` stays at `300` until you have logged in over HTTPS and everything works; then raise it to `31536000`.
- The email settings, `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL` and `ADMINS`.
- The client IDs and secrets of the connectors you will use. Each provider's developer console asks for a callback address: `https://<SITE_DOMAIN>/<connector>/callback`, for example `https://<SITE_DOMAIN>/github/callback` or `https://<SITE_DOMAIN>/slack/callback`.
- `MAX_IMPORT_HISTORY_DAYS`: 45 to start with, see [Backfilling history](#backfilling-history).

gunicorn starts 3 worker processes with one thread each (`GUNICORN_WORKERS`, `GUNICORN_THREADS`). Give it about two workers per CPU. The workers use gunicorn's threaded worker class, so `GUNICORN_THREADS` can be raised later to serve more requests at once with less memory; check that pages stay correct under load before relying on it.

`backup.env` can stay as it is for now; see [Backups](#backups).

Every variable is described in the example files. Keep the three files readable by their owner only (`chmod 600`, owned by the account that runs Compose) and never commit them (`deploy/.gitignore` ignores them).

## First start

```
cd /opt/savannah/deploy
docker compose up -d
docker compose ps
```

`up` builds the images first; the first build takes a few minutes. `web` runs the migrations before gunicorn starts, so it takes a minute to become healthy; `caddy` and `scheduler` wait for it. Follow along with `docker compose logs -f web caddy`. When Caddy logs `certificate obtained successfully`, open `https://<SITE_DOMAIN>/login/`.

Each start prints the deployment checks. Five warnings are expected and do not stop anything: `security.W005` and `security.W021` (HSTS covers this name only and is not preloaded), `security.W008` (Caddy redirects HTTP to HTTPS, not Django), `fields.W340` on `corm.Opportunity.activities`, and `fields.E010` on `corm.UploadedFile.mapping`, which is reported as a warning despite its name. Every `manage.py` run, including each scheduled job, also prints a "Loaded plugin" line per connector and a `CryptographyDeprecationWarning`; that is noise, not a failure.

If `web` keeps restarting, `docker compose logs web` shows why: usually a setting in `app.env` that Savannah or the image refuses (it names the variable), or an error from Django's deployment checks.

## The first user and the community

Create the administrator. Use the username you set as `SYSTEM_USER` (`admin` by default): Savannah sends its system emails, such as password resets, as that account, and they fail if it does not exist.

```
docker compose exec web python manage.py createsuperuser --username admin
```

For a scripted setup, `createsuperuser --noinput` reads the password from `DJANGO_SUPERUSER_PASSWORD`. In bash, read it without echoing it, and pass the variable by name so the password stays out of the shell history and the process list:

```
read -rsp 'Password: ' DJANGO_SUPERUSER_PASSWORD; echo; export DJANGO_SUPERUSER_PASSWORD
docker compose exec -e DJANGO_SUPERUSER_PASSWORD web python manage.py createsuperuser --noinput --username admin --email <address>
unset DJANGO_SUPERUSER_PASSWORD
```

This way does not check the password's strength, so use a long random one.

Then create the community, owned by that user. Either log in and go to `/community/new`, or:

```
docker compose exec web python manage.py createcommunity "Mautic"
```

`createcommunity` makes the first staff user the owner; pass `--owner_id <user id>` to choose another. The community is active straight away, so the scheduled jobs include it. Open `/dashboard/<community id>/`, then add sources under **Sources**.

**Sources** lists every connector, including those whose client ID and secret are not set in `app.env`. Clicking one of those sends you to the provider with no client ID, which shows an error; Twitter shows a server error instead. Set up a connector's credentials before adding it.

The **API Integration** source is for tools that send activity to Savannah themselves, such as Zapier or a script. Add it under **Sources**; its channels page shows the token. Requests go to `https://<SITE_DOMAIN>/api/v1/` with the header `Authorization: Token <token>`. Open the community's dashboard before going to the API Integration add page, since that page works out the community from your session.

Invite the other people who will look after the community under **Managers** (`/managers/<community id>/`); the invitation is sent by email. Only superusers and staff users with the "Can add Community" permission can create communities.

## Scheduled jobs

The `scheduler` service runs `deploy/crontab` with supercronic. Every job runs `manage.py` through `savannah-job`, which logs a line when the job starts and when it ends, with its exit status and duration. See them with `docker compose logs -f scheduler`. Times are UTC.

Run exactly one `scheduler` against a database. Imports take turns through a lock inside that container, so a second scheduler, on this machine or another, could import the same channel twice at once.

| When | Command | Why then |
| --- | --- | --- |
| Every 5 minutes | `process_uploads` | Processes CSV files that people upload for import; they should not wait long. Only one run at a time. |
| Every 15 minutes | `import all --new` | Gives a source that was just added its first import, instead of waiting up to an hour. |
| Hourly, staggered: slack :02, discord :06, github :10, gitlab :14, discourse :18, stackexchange :22, reddit :26, rss :34, ical :38, meetup :42, twitter :48, facebook :52, salesforce :56 | `import <plugin>` | Incremental import of every enabled source of that kind, from where the last import stopped. Savannah gives up on a channel after 24 failed imports and on a source after 48, which assumes hourly runs. A plugin with no sources finishes in a second. |
| Daily 00:20 | `tag_conversations` | Applies tag keywords to the past year's conversations. |
| Daily 00:40 | `tag_contributions` | Tags contributions from their conversations. |
| Daily 01:00 | `make_connections` | Recomputes who talks with whom. |
| Daily 01:20 | `set_company_info` | Assigns members to companies by email domain. |
| Daily 01:40 | `level_check` | Recomputes member levels (participant, contributor, core) per project. |
| Daily 02:00 | `activity_check` | Notifies managers of members who went quiet or came back. Runs exactly once a day: it looks at a one-day window. |
| Daily 03:00 | `gift_impact` | Measures the effect of gifts on activity. |
| Daily 03:15 | `event_impact` | Measures the effect of events on activity. |
| Daily 03:30 | `make_insights` | Insights for the dashboard (burnout risk, trending tags, new core members). It does not repeat an insight it has already made. |
| Daily 04:00 | `make_suggestions` | Suggested merges, tags and follow-ups for managers to accept or dismiss. |
| Daily 05:30 | `clearsessions` | Deletes expired login sessions. |
| Sundays 05:00 | `update_member_info` | Refreshes member details from each source's API. It makes one API call per member identity, so it runs weekly. |
| Mondays 08:00 | `send_activity_emails` | Emails each manager who has notifications on a summary of what they missed since their last visit. |
| 1st of the month 06:00 | `make_reports` | Last month's growth report; it also writes or refreshes last year's annual report. |

The nightly jobs run after the day's imports, in the order the later ones depend on the earlier ones (levels before insights, for example).

Overlaps are handled in two ways:

- supercronic never starts a job while its previous run is still going.
- `manage.py import` refuses to start while another import is running in the same container, whatever the plugin. So every import job, and `update_member_info`, which uses the same credentials and rate limits, takes the lock `import` in `savannah-job`: a job that finds the lock taken waits for it instead of failing. If the lock is still taken after 55 minutes, for example during a long backfill or while GitHub's rate limit resets, the job logs `job skipped`, exits without an error and runs again at its next time. The staggered minutes mean an import normally finds the lock free.

The demo commands (`make_demo`, `refresh_demo_pool`, `update_demos`, `chown_demo`) are for the hosted demo and are not scheduled.

To run a job by hand, run it the same way inside the scheduler container:

```
docker compose exec scheduler savannah-job level_check
docker compose exec scheduler savannah-job --lock import import github
```

Always run imports in the scheduler container, never with `docker compose exec web` or `docker compose run`: the lock that keeps imports apart only works inside one container.

To be told when a scheduled job fails, set `SAVANNAH_JOB_FAILURE_URL` in `app.env` to an address that accepts a POST, for example a [Healthchecks.io](https://healthchecks.io) check's `/fail` address or a chat webhook.

## Backfilling history

The first import of a channel goes back `MAX_IMPORT_HISTORY_DAYS` days, newest activity first. 45 days gets a new installation going in minutes rather than hours. Once it is running, bring in a year of history by importing one source at a time again with `--full`, which imports each of the source's channels from `MAX_IMPORT_HISTORY_DAYS` days ago. Already imported activity is updated, not duplicated.

Before you start:

- **Do not set up outgoing webhooks until the backfill is finished.** `level_check` sends one for every member who reaches a new level, and a year of history moves a lot of members up at once.
- Choose a quiet time. Only one import runs at a time, so the hourly imports pause while a backfill runs and catch up afterwards from where they stopped.
- RSS feeds cannot be backfilled: a feed only holds its most recent items. The first import takes everything in the feed, however old, whatever `MAX_IMPORT_HISTORY_DAYS` says. Other providers limit how fast and how far back their APIs can be read, and some plans keep only recent history. A full import pauses five seconds between channels; if a provider starts refusing requests, wait and try again later.

Then, one source at a time:

1. Find the source's id: it is the number in the address of the source's page under **Sources**, or run:

   ```
   docker compose exec web python manage.py shell -c "from corm.models import Source; [print(s.id, s.connector, s) for s in Source.objects.all()]"
   ```

2. Run the full import with a year of history, inside `tmux` or `screen` so that it survives a dropped SSH connection:

   ```
   docker compose exec -e MAX_IMPORT_HISTORY_DAYS=365 scheduler \
       savannah-job --lock import import discourse --full --source 3
   ```

   Use the plugin name of the source (`discourse`, `stackexchange`, `reddit`, `slack`, `github` and so on). Run it in the scheduler container and through `savannah-job --lock import`, as shown: it then waits for a scheduled import that is already running, and the scheduled imports wait for it instead of failing. `-e` sets the longer history for this run only; the hourly imports keep the value in `app.env`.

3. When it has finished, run the processing that the nightly jobs would do, in this order, so that the dashboards reflect the new history:

   ```
   for job in tag_conversations tag_contributions make_connections level_check; do
       docker compose exec scheduler savannah-job "$job"
   done
   ```

4. Go on to the next source.

A good order is Discourse, Stack Exchange, Reddit and Slack, with GitHub last: GitHub's hourly rate limit makes a large organisation's history take several hours, with pauses of up to an hour while the limit resets.

To make every new channel start with a longer history from now on, set `MAX_IMPORT_HISTORY_DAYS` in `app.env` and run `docker compose up -d` to restart the services with it.

## Backups

Every day at `BACKUP_TIME` (02:30 UTC by default) the `backup` service writes two files to the `backups` volume:

- `savannah-db-<time>.dump`: the database, from `pg_dump --format=custom`. It is read back with `pg_restore --list` straight away, so a truncated dump counts as a failed backup.
- `savannah-media-<time>.tar.gz`: the media files (community icons, avatars, uploaded import files).

The files are readable by the backup service's user only. When the off-site copy is on, it is made first; then local files older than `BACKUP_KEEP_DAYS` (14) days are deleted. To make a backup now, for example before an upgrade:

```
docker compose exec backup savannah-backup now
docker compose exec backup ls -lh /backups
```

To be warned when backups stop, set `BACKUP_HEARTBEAT_URL` in `backup.env` to an address that a monitoring service expects to be called every day (a [Healthchecks.io](https://healthchecks.io) check, for example), and `BACKUP_FAILURE_URL` to its failure address. The backup service calls the first after every good backup and the second after a failed one.

The backups volume is on the same disk as the database, so it does not protect against losing the server. For that, turn on the off-site copies.

### Off-site copies (S3-compatible object storage)

When `BACKUP_S3_BUCKET` is set, each nightly backup is also sent to that bucket with restic, which encrypts it on the server with `BACKUP_RESTIC_PASSWORD` before sending. restic keeps 14 daily, 8 weekly and 12 monthly snapshots (change with `BACKUP_S3_KEEP_*`), and every Sunday it reads back 5% of the stored data to check it. With `BACKUP_S3_BUCKET` empty, this step is skipped and the log says so.

For OVHcloud Object Storage:

1. In the Control Panel, under Public Cloud, create an Object Storage user with read and write rights and note its access key and secret key.
2. Create an S3 bucket in the region you want (a different one from the server's data centre gives more protection), for example `mautic-savannah-backups` in Gravelines.
3. Protect the backups from someone who gets hold of the server and its key. Either:
   - turn on versioning for the bucket, with a lifecycle rule that removes old versions after, say, 30 days, or Object Lock with a retention period: deleted or overwritten backups can then still be recovered; or
   - give the server a key that can write but not delete, set `BACKUP_S3_PRUNE=false` in `backup.env`, and remove old snapshots from another machine with a key that can (`restic forget --prune` with the same `--keep-*` options). Check that a backup still succeeds with the restricted key.
4. In `backup.env`:

   ```
   BACKUP_S3_ENDPOINT=https://s3.gra.io.cloud.ovh.net
   BACKUP_S3_REGION=gra
   BACKUP_S3_BUCKET=mautic-savannah-backups
   BACKUP_S3_ACCESS_KEY=...
   BACKUP_S3_SECRET_KEY=...
   BACKUP_RESTIC_PASSWORD=<generated as above>
   ```

5. **Store `BACKUP_RESTIC_PASSWORD` somewhere other than the server**, for example in the project's password manager. Without it the off-site copies cannot be decrypted by anyone, including you.
6. Run `docker compose up -d backup` to restart the service with the new settings, then `docker compose exec backup savannah-backup now`. The first run creates the restic repository. Check it with:

   ```
   docker compose exec backup savannah-backup restic snapshots
   ```

Other S3-compatible services (Scaleway, Backblaze B2, AWS) work the same way with their endpoint and region.

### Restoring

Restore onto a running installation, or onto a new server prepared as in [Configuration](#configuration) with the same three settings files.

1. Stop everything that uses the database, and keep `db` and `backup` running:

   ```
   docker compose stop caddy scheduler web
   docker compose up -d db backup
   ```

   On a new server, also build the app image, which step 4 needs: `docker compose build web`.

2. Choose the backup. Local backups are in `/backups`:

   ```
   docker compose exec backup ls -l /backups
   ```

   If the backup is not on this server, fetch it from the off-site copy. restic restores the files under their original path, so they appear in `/backups/restore/backups/`:

   ```
   docker compose exec backup savannah-backup restic snapshots
   docker compose exec backup savannah-backup restic restore latest --target /backups/restore
   docker compose exec backup ls -l /backups/restore/backups
   ```

   Use a snapshot ID instead of `latest` for an older one. In the next two steps, use the path of the file you chose, for example `/backups/savannah-db-20261209T023000Z.dump` for a local backup or `/backups/restore/backups/savannah-db-20261209T023000Z.dump` for one fetched from the off-site copy.

3. Restore the database:

   ```
   docker compose exec backup savannah-backup restore-db /backups/savannah-db-20261209T023000Z.dump --yes
   ```

   The dump is restored into a new database first. Only when that has worked is it swapped in under Savannah's database name; the database it replaces is kept under a name ending in `_before_restore_<time>`, which the command prints. If the restore fails, Savannah's database is left as it was. The command refuses to run while anything else is connected to the database; stop `web` and `scheduler` as in step 1 (or add `--force` to disconnect them). Once you are satisfied with the restored data, remove the old database:

   ```
   docker compose exec backup dropdb --maintenance-db=postgres savannah_before_restore_20261209T101500Z
   ```

4. Restore the media files. Extract them as the app's user, so that their owner is right. Use the `scheduler` service: it runs the same image as `web` but never builds it, so a restore cannot pick up newer code by accident:

   ```
   docker compose exec -T backup cat /backups/savannah-media-20261209T023000Z.tar.gz \
     | docker compose run --rm --no-deps -T --entrypoint tar scheduler -xzf - -C /srv/savannah/media
   ```

5. Start everything again: `docker compose up -d`. `web` applies any migrations the dump is missing, if the code is newer than the backup.
6. If you fetched files from the off-site copy, delete them: `docker compose exec backup rm -rf /backups/restore`.

Try a restore on a spare server now and then: a backup that has never been restored is a hope, not a backup.

## Upgrades

```
cd /opt/savannah/deploy
docker compose exec backup savannah-backup now
git pull
docker compose pull db caddy
docker compose build --pull --no-cache
docker compose up -d
docker compose logs -f web
```

- `pull db caddy` fetches the current images for the tags in `compose.yml`. PostgreSQL is pinned to its major version (16), so this brings its minor releases; Caddy is pinned to an exact version, which changes only when `compose.yml` does.
- `build --pull --no-cache` rebuilds Savannah's image and the backup image from freshly pulled base images and installs the Debian security updates published since. Without `--no-cache`, Docker would reuse the layers of the previous build, updates included as they were then.
- `up -d` replaces the containers whose image or settings changed. `web` applies new migrations and collects the new static files when it starts, and `scheduler` starts again once `web` is healthy.

Run this regularly, at least monthly, even without a new Savannah version, for the security updates. Read the release notes and compare the example files with your settings files for new settings before upgrading.

To go back, check out the previous version, build and start it, and if the new version had changed the database, restore the backup made before the upgrade.

Moving to a new PostgreSQL major version needs a dump and restore: make a backup, stop everything, change the image of `db` (and the `FROM` line of `deploy/backup/Dockerfile`, which must match), remove the `pgdata` volume (`docker volume rm savannah-prod_pgdata`), start `db` and `backup`, and restore as above.

## Logs and troubleshooting

- `docker compose logs -f web scheduler caddy backup`. Docker keeps up to 100 MB of logs per service.
- A management command: `docker compose exec web python manage.py <command>`. Imports and other scheduled jobs are the exception: run those in the scheduler container, as described under [Scheduled jobs](#scheduled-jobs).
- `deploy/compose.yml` fixes the project name (`savannah-prod`) and the image names (`savannah-app`, `savannah-backup`). A second copy on the same host, such as a staging site, needs its own `name:` and image names, or it replaces the production images when it builds.
- Access logs (Caddy's, in `docker compose logs caddy`) contain request addresses; treat them as sensitive.
- Django's deployment checks: `docker compose exec web python manage.py check --deploy`. They also run every time `web` starts, and an error stops it.
- To see Django's debug pages while troubleshooting, set `DJANGO_DEBUG=true` and `SAVANNAH_ALLOW_DEBUG=true` in `app.env` and run `docker compose up -d`. Anyone who can reach the site then sees internal details on error pages: block access or keep it short, and put both back afterwards.

## Security checklist

- [ ] Only ports 22, 80 and 443 are open, in the provider's firewall (ending with a rule that refuses everything else) and on the server (ufw). Check from another machine with `nmap -Pn <server>`.
- [ ] `db` and `web` have no `ports:` in `compose.yml`; `docker compose ps` shows published ports only for `caddy`.
- [ ] SSH accepts keys only, and root cannot log in.
- [ ] Security updates install automatically (`unattended-upgrades`).
- [ ] Secrets are only in `deploy/.env`, `deploy/app.env` and `deploy/backup.env`, which are `chmod 600`, owned by the account that runs Compose, and not in Git.
- [ ] `DJANGO_DEBUG=false` and `DJANGO_SECRET_KEY` is a long random value used nowhere else.
- [ ] `SECURE_HSTS_SECONDS` is raised to `31536000` once HTTPS works.
- [ ] Email goes through a transactional provider with SPF and DKIM.
- [ ] Off-site backups are on, the bucket keeps deleted versions (or the server's key cannot delete), `BACKUP_RESTIC_PASSWORD` is stored off the server, backups are monitored, and a restore has been tried.
- [ ] Images are rebuilt with security updates at least monthly (see [Upgrades](#upgrades)).
- [ ] Only people who need it have a superuser account, and the Django admin (`/admin/`) uses strong passwords.
