# Self-hosting Savannah

This guide runs Savannah on one Linux server with Docker, using the files in `deploy/`. Billing is off: there are no plans and every community is unlimited.

What runs, all from `deploy/compose.yml`:

| Service | What it does |
| --- | --- |
| `db` | PostgreSQL 16. Not reachable from outside the server. |
| `web` | Savannah under gunicorn. On start it runs Django's deployment checks, applies migrations and collects the static files. |
| `scheduler` | The same image, running the periodic jobs (imports, tagging, reports) with [supercronic](https://github.com/aptible/supercronic). |
| `caddy` | The only service with open ports (80 and 443). Gets the HTTPS certificate, forwards requests to `web` and serves the static files and the published media files itself. |
| `backup` | A nightly `pg_dump` and media archive, kept on the server and, optionally, copied encrypted to S3-compatible object storage with [restic](https://restic.net). |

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

- **SSH keys only.** Add your public key when ordering, or later to `~/.ssh/authorized_keys` of the `ubuntu` user. Check that you can log in with the key, then set `PasswordAuthentication no` and `PermitRootLogin no` in `/etc/ssh/sshd_config.d/00-hardening.conf` and run `sudo systemctl restart ssh`.
- **Firewall, twice.** In the OVHcloud Control Panel, enable the Network Firewall for the server's IP and allow only TCP 22, 80 and 443 and UDP 443 (HTTP/3), plus established connections. On the server, do the same with ufw:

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
chmod 600 .env
```

Edit `.env`. At least:

- `DJANGO_SECRET_KEY` and `DATABASE_PASSWORD`: long random values, for example from `openssl rand -base64 48 | tr -d '/+='` (avoid `$` in values; compose treats it as a variable).
- `DJANGO_DEBUG=false`. The image will not start web or the scheduler otherwise, because Savannah runs in debug mode when the variable is not set.
- `SITE_DOMAIN`, `DJANGO_ALLOWED_HOSTS` (the same name) and `SITE_ROOT` (`https://` and the name, no slash at the end).
- `SECURE_HSTS_SECONDS`: the example says a year. On day one use `300`, and raise it to `31536000` once you have logged in over HTTPS and everything works.
- The email settings, `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL` and `ADMINS`.
- The client IDs and secrets of the connectors you will use. Each provider's developer console asks for a callback address; it is on your `SITE_ROOT`.
- `MAX_IMPORT_HISTORY_DAYS`: 45 to start with, see [Backfilling history](#backfilling-history).

Every variable is described in `.env.example`. The file holds every secret Savannah has: keep it readable by its owner only (`chmod 600`) and never commit it (`deploy/.gitignore` ignores it).

## First start

```
cd /opt/savannah/deploy
docker compose build
docker compose up -d
docker compose ps
```

The first build takes a few minutes. `web` runs the migrations before gunicorn starts, so it takes a minute to become healthy; `caddy` and `scheduler` wait for it. Follow along with `docker compose logs -f web caddy`. When Caddy logs `certificate obtained successfully`, open `https://<SITE_DOMAIN>/login/`.

If `web` keeps restarting, `docker compose logs web` shows why: usually a setting in `.env` that Savannah refuses (it names the variable), or an error from Django's deployment checks.

## The first user and the community

Create the administrator. Use the username you set as `SYSTEM_USER` (`admin` by default): Savannah sends its system emails, such as password resets, as that account, and they fail if it does not exist.

```
docker compose exec web python manage.py createsuperuser --username admin
```

Then create the community, owned by that user. Either log in and go to `/community/new`, or:

```
docker compose exec web python manage.py createcommunity "Mautic"
```

`createcommunity` makes the first staff user the owner; pass `--owner_id <user id>` to choose another. The community is active straight away, so the scheduled jobs include it. Open `/dashboard/<community id>/`, then add sources under **Sources**.

Invite the other people who will look after the community under **Managers** (`/managers/<community id>/`); the invitation is sent by email. Only superusers and staff users with the "Can add Community" permission can create communities.

## Scheduled jobs

The `scheduler` service runs `deploy/crontab` with supercronic. Every job runs `manage.py` through `savannah-job`, which logs a line when the job starts and when it ends, with its exit status and duration. See them with `docker compose logs -f scheduler`. Times are UTC.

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

## Backfilling history

The first import of a channel goes back `MAX_IMPORT_HISTORY_DAYS` days, newest activity first. 45 days gets a new installation going in minutes rather than hours. Once it is running, bring in a year of history by importing one source at a time again with `--full`, which imports each of the source's channels from `MAX_IMPORT_HISTORY_DAYS` days ago. Already imported activity is updated, not duplicated.

Before you start:

- **Do not set up outgoing webhooks until the backfill is finished.** `level_check` sends one for every member who reaches a new level, and a year of history moves a lot of members up at once.
- Choose a quiet time. Only one import runs at a time, so the hourly imports pause while a backfill runs and catch up afterwards from where they stopped.
- RSS feeds cannot be backfilled: a feed only holds its most recent items. Other providers limit how fast and how far back their APIs can be read, and some plans keep only recent history. A full import pauses five seconds between channels; if a provider starts refusing requests, wait and try again later.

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

   Use the plugin name of the source (`discourse`, `stackexchange`, `reddit`, `slack`, `github` and so on). Run it in the scheduler container and through `savannah-job --lock import`, as shown: it then waits for a scheduled import that is already running, and the scheduled imports wait for it instead of failing. `-e` sets the longer history for this run only; the hourly imports keep the value in `.env`.

3. When it has finished, run the processing that the nightly jobs would do, in this order, so that the dashboards reflect the new history:

   ```
   for job in tag_conversations tag_contributions make_connections level_check; do
       docker compose exec scheduler savannah-job "$job"
   done
   ```

4. Go on to the next source.

A good order is Discourse, Stack Exchange, Reddit and Slack, with GitHub last: GitHub's hourly rate limit makes a large organisation's history take several hours, with pauses of up to an hour while the limit resets.

To make every new channel start with a longer history from now on, set `MAX_IMPORT_HISTORY_DAYS` in `.env` and run `docker compose up -d` to restart the services with it.

## Backups

Every day at `BACKUP_TIME` (02:30 UTC by default) the `backup` service writes two files to the `backups` volume:

- `savannah-db-<time>.dump`: the database, from `pg_dump --format=custom`.
- `savannah-media-<time>.tar.gz`: the media files (community icons, avatars, uploaded import files).

Files older than `BACKUP_KEEP_DAYS` (14) days are deleted. To make a backup now, for example before an upgrade:

```
docker compose exec backup savannah-backup now
docker compose exec backup ls -lh /backups
```

The backups volume is on the same disk as the database, so it does not protect against losing the server. For that, turn on the off-site copies.

### Off-site copies (S3-compatible object storage)

When `BACKUP_S3_BUCKET` is set, each nightly backup is also sent to that bucket with restic, which encrypts it on the server with `BACKUP_RESTIC_PASSWORD` before sending. restic keeps 14 daily, 8 weekly and 12 monthly snapshots (change with `BACKUP_S3_KEEP_*`). With `BACKUP_S3_BUCKET` empty, this step is skipped and the log says so.

For OVHcloud Object Storage:

1. In the Control Panel, under Public Cloud, create an Object Storage user with read and write rights and note its access key and secret key.
2. Create an S3 bucket in the region you want (a different one from the server's data centre gives more protection), for example `mautic-savannah-backups` in Gravelines.
3. In `.env`:

   ```
   BACKUP_S3_ENDPOINT=https://s3.gra.io.cloud.ovh.net
   BACKUP_S3_REGION=gra
   BACKUP_S3_BUCKET=mautic-savannah-backups
   BACKUP_S3_ACCESS_KEY=...
   BACKUP_S3_SECRET_KEY=...
   BACKUP_RESTIC_PASSWORD=<a long random value>
   ```

4. **Store `BACKUP_RESTIC_PASSWORD` somewhere other than the server**, for example in the project's password manager. Without it the off-site copies cannot be decrypted by anyone, including you.
5. Run `docker compose up -d backup` to restart the service with the new settings, then `docker compose exec backup savannah-backup now`. The first run creates the restic repository. Check it with:

   ```
   docker compose exec backup savannah-backup restic snapshots
   ```

Other S3-compatible services (Scaleway, Backblaze B2, AWS) work the same way with their endpoint and region.

### Restoring

Restore onto a running installation, or onto a new server prepared as in [Configuration](#configuration) with the same `.env`.

1. Stop everything that uses the database, and keep `db` and `backup` running:

   ```
   docker compose stop caddy scheduler web
   docker compose up -d db backup
   ```

2. If the backup is not on this server, fetch it from the off-site copy. This writes the files to `/backups/restore/backups/` in the backups volume:

   ```
   docker compose exec backup savannah-backup restic snapshots
   docker compose exec backup savannah-backup restic restore latest --target /backups/restore
   docker compose exec backup ls -l /backups/restore/backups
   ```

   Use a snapshot ID instead of `latest` for an older one.

3. Restore the database. This drops the database and creates it again from the dump:

   ```
   docker compose exec backup savannah-backup restore-db /backups/savannah-db-20261209T023000Z.dump --yes
   ```

4. Restore the media files. Extract them as the web container's user, so that their owner is right:

   ```
   docker compose cp backup:/backups/savannah-media-20261209T023000Z.tar.gz /tmp/media.tar.gz
   docker compose run --rm --no-deps -T --entrypoint tar web -xzf - -C /srv/savannah/media < /tmp/media.tar.gz
   rm /tmp/media.tar.gz
   ```

5. Start everything again: `docker compose up -d`. `web` applies any migrations the dump is missing, if the code is newer than the backup.

Try a restore on a spare server now and then: a backup that has never been restored is a hope, not a backup.

## Upgrades

```
cd /opt/savannah
docker compose -f deploy/compose.yml exec backup savannah-backup now
git pull
cd deploy
docker compose build --pull
docker compose up -d
docker compose logs -f web
```

`--pull` also fetches security updates of the base images. `web` applies new migrations and collects the new static files when it starts, and `scheduler` starts again once `web` is healthy. Read the release notes and compare `.env.example` with your `.env` for new settings before upgrading.

To go back, check out the previous version, build and start it, and if the new version had changed the database, restore the backup made before the upgrade.

Images of PostgreSQL and Caddy are pinned in `compose.yml` (PostgreSQL by major version, so `build --pull` and `up -d` bring its minor updates). Moving to a new PostgreSQL major version needs a dump and restore: make a backup, stop everything, change the image, remove the `pgdata` volume (`docker volume rm savannah-prod_pgdata`), start `db` and `backup`, and restore as above.

## Logs and troubleshooting

- `docker compose logs -f web scheduler caddy backup`. Docker keeps up to 100 MB of logs per service.
- A management command: `docker compose exec web python manage.py <command>`.
- Django's deployment checks: `docker compose exec web python manage.py check --deploy`. They also run every time `web` starts, and an error stops it.
- To see Django's debug pages while troubleshooting, set `DJANGO_DEBUG=true` and `SAVANNAH_ALLOW_DEBUG=true` in `.env` and run `docker compose up -d`. Anyone who can reach the site then sees internal details on error pages: block access or keep it short, and put both back afterwards.

## Security checklist

- [ ] Only ports 22, 80 and 443 are open, in the provider's firewall and on the server (ufw). Check from another machine with `nmap -Pn <server>`.
- [ ] `db` and `web` have no `ports:` in `compose.yml`; `docker compose ps` shows published ports only for `caddy`.
- [ ] SSH accepts keys only, and root cannot log in.
- [ ] Security updates install automatically (`unattended-upgrades`).
- [ ] Secrets are only in `deploy/.env`, which is `chmod 600`, owned by the account that runs compose, and not in Git.
- [ ] `DJANGO_DEBUG=false` and `DJANGO_SECRET_KEY` is a long random value used nowhere else.
- [ ] `SECURE_HSTS_SECONDS` is raised to `31536000` once HTTPS works.
- [ ] Email goes through a transactional provider with SPF and DKIM.
- [ ] Off-site backups are on, `BACKUP_RESTIC_PASSWORD` is stored off the server, and a restore has been tried.
- [ ] Only people who need it have a superuser account, and the Django admin (`/admin/`) uses strong passwords.
