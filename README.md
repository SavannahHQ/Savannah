# Savannah

Join the beta testing program at [SavannahHQ.com](https://savannahhq.com)

![Community Dashboard](./docs/screenshots/Dashboard.png)

## Create a Development environment

To get started running Savannah in your development environment, first create a Python 3.8 virtualenv (the requirements are pinned for that version):

```
virtualenv --python=python3.8 ./env
```

Then install the requirements:

```
./env/bin/pip install -r requirements.txt
```

On Linux, on both x86_64 and ARM, this needs no compiler or system library: every package with compiled parts is installed as a ready-built wheel.

**If you already run Savannah with billing, install `requirements-billing.txt` as well as `requirements.txt` from now on.** dj-stripe and stripe have moved there, and Savannah does not start with billing on until they are installed. A settings module that does not import `savannah.settings` also has to define `BILLING_ENABLED` itself, `True` if `billing` is in its `INSTALLED_APPS` and `False` if not.

Savannah can charge for plans through Stripe, the way the hosted service does. That is controlled by the `BILLING_ENABLED` environment variable and it is **on unless you turn it off**. Choose one of the two before going further:

- To run your own Savannah without billing, turn it off. Nothing more needs to be installed. See [Running without billing](#running-without-billing).

  ```
  export BILLING_ENABLED=false
  ```

- To run with billing, also install its requirements and give dj-stripe your Stripe keys, in your settings module or as [environment variables](#configuring-savannah-with-environment-variables). `migrate`, `runserver` and every other command stop with dj-stripe's `Could not find a Stripe API key` until `STRIPE_TEST_SECRET_KEY` or `STRIPE_LIVE_SECRET_KEY`, `STRIPE_LIVE_MODE` and `DJSTRIPE_WEBHOOK_SECRET` are set. The billing pages also read `STRIPE_SECRET_KEY`, `STRIPE_PUBLIC_KEY` and `STRIPE_PRODUCT_ID`.

  ```
  ./env/bin/pip install -r requirements.txt -r requirements-billing.txt
  ```

Next you'll need to initialize the database and create an admin account:

```
./env/bin/python manage.py migrate
./env/bin/python manage.py createsuperuser
```

This will create an SQLite database at ./db.sqlite in your local directory.

Finally run the development server:

```
./env/bin/python manage.py runserver
```

## Setting up Savannah

**WARNING** Savannah is still in very early development and still has a lot of usability rough edges and missing functionality.

To log in to Savannah go to http://localhost:8000/login and log in.

Once logged in, create your first community:

- Without billing, communities are created by users who may add a community in the admin: superusers, such as the account `createsuperuser` made, and staff users who have been given the "Can add Community" permission. Go to http://localhost:8000/community/new, or run `./env/bin/python manage.py createcommunity "My Community"`, which makes the first staff user the owner unless you pass `--owner_id`. Either way the community is active straight away.
- With billing, http://localhost:8000/community/new takes any signed-in user through choosing a plan and subscribing.

You can now view the Savannah dashboard at http://localhost:8000/dashboard/1/

Savannah can import data from Slack, Github, Discourse and RSS feeds. To import, create a `Source` from the `Sources` page.


### Running importers

Once you've created your `Source` you can run the importers with

```
./env/bin/python manage.py import (slack|github|discourse|rss)
```

### Source sign-ins

Most sources sign in to their service, with a connected account or an API key. The `Sign-ins` button on the `Sources` page shows whether each source can still sign in, and when it was last checked. There you can:

- check a source's sign-in now (once a minute per source),
- reconnect a source whose connected account has stopped working, which keeps its channels, conversations and members,
- give a source that uses an API key a new key, which is only saved once the service accepts it.

Adding a source the community already has offers to reconnect the existing one instead. Deleting a source shows what would be lost and offers to disable it instead.

When a source's sign-in starts failing, during an import or a check, Savannah emails the community's managers once, unless they have turned emails off, and shows a notification. It does not email again until the sign-in works again. To check every enabled source in active communities, with one request each, run:

```
./env/bin/python manage.py check_source_auth
```

`--community` or `--source` limits it to one community or source, `--dry-run` lists the sources it would check, and `--pause` sets the seconds between sources (default 1). It exits with an error only when a source could not be checked at all, not when a sign-in is failing.

#### GitHub sign-ins that expire

A GitHub OAuth app can have token expiration turned on in its optional features, and GitHub says that OAuth apps registered from 5 January 2027 will only be given tokens that expire. You can leave it on. A GitHub sign-in then lasts eight hours, and GitHub also gives Savannah a refresh token, which Savannah uses to renew the sign-in by itself. It does so before an import or a check when the sign-in has expired or is about to, and once when GitHub refuses it part way through an import. A refresh token works only once, so every GitHub source connected with the same sign-in is renewed with it.

The refresh token expires too, after about six months without use. Running `check_source_auth` every day, or importing regularly, keeps it in use. If it does lapse, or GitHub refuses it, the source's sign-in is marked as failing and the managers are told, as for any other sign-in, and you reconnect the source from the `Sign-ins` page. If GitHub cannot be reached while Savannah renews a sign-in, or answers with an error other than refusing it, the import stops without counting as a failed import, the sign-in's status stays as it was, and the next import or check tries again.

With token expiration off, GitHub sends no refresh token and a sign-in lasts until it is revoked, as before.

### Tagging data

You can create `Tags` for your members and conversations from the Django admin interface. If you specify keywords for your tag, all imported conversations will be checked for those keywords and, if found, that `Tag` will be automatically applied to them.

Some useful tags to consider are `thankful` with keywords `thanks, thank you`, and `greeting` with keywords `welcome, hello, hi`.

To auto-tag conversations & contributions, run:
```
./env/bin/python manage.py tag_conversations
./env/bin/python manage.py tag_contributions
```

## Configuring Savannah with environment variables

`savannah/settings.py` reads its settings from environment variables, so a production installation needs no settings module of its own: run it with `DJANGO_SETTINGS_MODULE=savannah.settings`. A variable that is not set, or is set to nothing, keeps the default, which is the development setup described above. Yes/no variables take `true`, `1`, `yes` or `on` and `false`, `0`, `no` or `off`; Savannah refuses to start with a value it does not understand.

For production, set at least:

| Variable | Default | |
| --- | --- | --- |
| `DJANGO_DEBUG` | `true` | Set it to `false`, which also makes Savannah trust `X-Forwarded-Proto` from the proxy in front of it, send cookies over HTTPS only and log to standard output. Once `DJANGO_ALLOWED_HOSTS` names a host other than this computer it has to be set: to `false`, or deliberately to `true` for a site that is only for testing. |
| `DJANGO_SECRET_KEY` | a published development key | Required when `DJANGO_DEBUG` is false, and when `DJANGO_ALLOWED_HOSTS` names any host other than this computer: Savannah does not start without it. With `DJANGO_DEBUG` false it has to be at least 50 characters long, and it may never be a key published in the repository. |
| `DJANGO_ALLOWED_HOSTS` | none | Host names Savannah answers to, separated by commas. |
| `SITE_ROOT`, `SITE_DOMAIN`, `SITE_NAME` | `https://savannahcrm.com`, `savannahcrm.com`, `Savannah CRM` | The address Savannah is reached at, with no slash at the end, its host name, and the name shown in pages and emails. |
| `DATABASE_HOST` | none | Setting it makes Savannah use PostgreSQL instead of SQLite, with `DATABASE_PORT` (`5432`), `DATABASE_NAME` (`savannah`), `DATABASE_USER` (`savannah`), `DATABASE_PASSWORD` and `DATABASE_CONN_MAX_AGE` (`0` seconds). |
| `EMAIL_HOST` | `localhost` | The SMTP server, with `EMAIL_PORT` (`25`), `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, and `EMAIL_USE_TLS` or `EMAIL_USE_SSL` (both `false`). `EMAIL_TIMEOUT` (`20`) is how many seconds to wait for the server. `EMAIL_BACKEND` replaces SMTP with another Django email backend. |
| `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL` | `SavannahHQ <noreply@savannahhq.com>`, `root@localhost` | The sender of Savannah's emails and of error reports. |
| `ADMINS` | none | Who receives error reports and is told about new communities, as `Name <name@example.org>, Other <other@example.org>`. |

Also available:

- `DJANGO_CSRF_TRUSTED_ORIGINS`: other sites whose forms may post to Savannah, separated by commas.
- `STATIC_ROOT` and `MEDIA_ROOT` (`./static/` and `./media/`): where `collectstatic` puts static files and where uploads are stored.
- `MAX_IMPORT_HISTORY_DAYS` (`180`): how many days back a channel's first import goes.
- `LOG_LEVEL` (`INFO`): the level logged to standard output when `DJANGO_DEBUG` is false. Third-party HTTP libraries log credentials at DEBUG, so they are kept at WARNING whatever this says.
- `SECURE_HSTS_SECONDS` (`0`, which sends no HSTS header), `SECURE_HSTS_INCLUDE_SUBDOMAINS`, `SECURE_HSTS_PRELOAD` and `SECURE_SSL_REDIRECT` (all `false`): used only when `DJANGO_DEBUG` is false. Try HSTS with a few minutes before setting a long time, because browsers that have seen it refuse plain HTTP until it runs out.
- The connectors' OAuth applications, each in the variable of the same name as its setting: `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, `SLACK_SIGNING_SECRET`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITLAB_CLIENT_ID`, `GITLAB_CLIENT_SECRET`, `DISCORD_CLIENT_ID`, `DISCORD_APP_SECRET`, `DISCORD_BOT_SECRET`, `FACEBOOK_CLIENT_ID`, `FACEBOOK_CLIENT_SECRET`, `MEETUP_CLIENT_ID`, `MEETUP_CLIENT_SECRET`, `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `STACKEXCHANGE_CLIENT_ID`, `STACKEXCHANGE_CLIENT_KEY`, `STACKEXCHANGE_CLIENT_SECRET`, `TWITTER_CLIENT_ID`, `TWITTER_CLIENT_SECRET`, `SALESFORCE_CLIENT_ID`, `SALESFORCE_CLIENT_SECRET` and `SALESFORCE_PACKAGE_URL`. A connector whose settings are not set is still listed, but connecting it fails until they are set.
- `REDDIT_USER_AGENT`: the User-Agent sent to Reddit. Reddit asks for `<platform>:<app id>:<version> (by /u/<username>)`, for example `web:org.example.savannah:1.0 (by /u/your-reddit-username)`. When it is not set, a generic one without a username is sent.
- `SLACK_THREAD_LOOKBACK_DAYS` (`1`): how many days before the import window a Slack thread may have started and still have its new replies imported.
- `GOOGLE_ANALYTICS_ID`, `FONTAWESOME_KIT_URL`, `SAVANAH_NEWSLETTER` and `SYSTEM_USER` (`admin`).
- With billing on, dj-stripe's and the billing pages' Stripe settings: `STRIPE_LIVE_MODE`, `STRIPE_LIVE_SECRET_KEY`, `STRIPE_LIVE_PUBLIC_KEY`, `STRIPE_TEST_SECRET_KEY`, `STRIPE_TEST_PUBLIC_KEY`, `DJSTRIPE_WEBHOOK_SECRET`, `STRIPE_SECRET_KEY`, `STRIPE_PUBLIC_KEY` and `STRIPE_PRODUCT_ID`.

Savannah has to run behind a proxy that terminates HTTPS and sets `X-Forwarded-Proto` itself, replacing any value a client sent. Savannah takes that header's word for whether a request came over HTTPS, so do not publish the application's own port: every request has to come through the proxy.

A settings module that starts with `from savannah.settings import *` can change other settings after it, but `DJANGO_DEBUG`, and with it the secure cookies and the proxy header, has to come from the environment: they are decided when `savannah/settings.py` reads it.

## Running without billing

Set the environment variable `BILLING_ENABLED=false` for every process that runs Savannah: the web server, `manage.py` and the scheduled commands. `0`, `no` and `off` mean the same; `true`, `1`, `yes` and `on` turn billing on, as does leaving the variable unset or empty; anything else is refused. Set it in the environment and not by assigning `BILLING_ENABLED` in a settings module, because `savannah/settings.py` decides which apps to load when it reads the variable. If a settings module assigns a different value, Savannah stops at start with a message that says so.

With billing off:

- `requirements.txt` is all you install. dj-stripe and stripe are not needed and no Stripe key has to be set.
- The `billing` and `djstripe` apps are not loaded and there are no `/billing/` pages, no Billing menu and no Subscription card.
- Every community is on the "Unlimited" plan: any number of managers, sources, tags and segments, and the sales integration.
- Communities are created by users who may add one in the admin (superusers, and staff users with the "Can add Community" permission), at `/community/new` or with `manage.py createcommunity`. Other users are not offered "New Community" and are told to ask an administrator. A new community is active straight away, so the importers and the other scheduled commands pick it up.

### Communities that are not active

The scheduled commands only work on communities whose status is Active. With billing on, Stripe moves a community between Setup, Active, Suspended and Deactive. With billing off nothing does that for you, and Savannah does not change the status of communities that already exist: a database that was used with billing may hold communities that were suspended or deactivated for a reason. Such a community shows a notice saying that it is not importing. To start it importing again, a site administrator opens it under Communities in the Django admin (`/admin/corm/community/`) and sets its status to Active.

### Turning billing off for an existing database

A database that has been migrated with billing on, for example a copy of a hosted database, contains the `billing_*` and `djstripe_*` tables. They still refer to your communities, so with billing off deleting a community fails with an `IntegrityError` until they are removed. Do this once, after setting `BILLING_ENABLED=false`:

```
./env/bin/python manage.py remove_billing_tables
```

It removes the tables that the `billing` and dj-stripe apps created, and no others: a table of your own whose name happens to start with `billing_` or `djstripe_` is left alone. It lists the tables, asks for confirmation and then drops them and forgets their migrations in one transaction. `--noinput` skips only the question: the tables are still listed. It refuses to run while `BILLING_ENABLED` is on.

If anything outside those tables depends on them, for example a view or a foreign key that you added, or a table that a different version of dj-stripe created, PostgreSQL refuses, nothing is removed and the message names what depends on them. Remove that yourself and run the command again. Tables named `billing_*` or `djstripe_*` that are still there afterwards are listed at the end, so that you can decide what to do with them.

The command supports PostgreSQL only. For a development database on SQLite, start a new database instead.

**This cannot be undone.** Organizations, plan assignments and the local copy of the Stripe data are deleted; nothing is changed in Stripe itself. Take a backup first if you might want them back.

Afterwards `manage.py migrate` has nothing to apply. The permissions of the removed models stay listed in the admin until you run `./env/bin/python manage.py remove_stale_contenttypes --include-stale-apps`.

To turn billing on again later, install `requirements-billing.txt`, unset `BILLING_ENABLED` and run `manage.py migrate`. That creates the billing tables again, empty. What was removed does not come back: every community then has no plan, so it gets the limits of a community without one and its owner is asked to subscribe, and plans have to be fetched from Stripe again with dj-stripe's `djstripe_sync_plans_from_stripe` command.

## Running the tests

The tests need Python 3.8 and a PostgreSQL server, because they build their database by running every migration the way a new PostgreSQL installation does.

Install the test tools next to the application requirements:

```
./env/bin/pip install -r requirements.txt -r requirements-billing.txt -r requirements-dev.txt
```

Tell the tests where PostgreSQL is and run them:

```
export DATABASE_HOST=localhost DATABASE_NAME=savannah DATABASE_USER=savannah DATABASE_PASSWORD=savannah
./env/bin/pytest
```

`DATABASE_PORT` defaults to 5432. The tests never touch `DATABASE_NAME` itself: they create and drop a separate `test_<DATABASE_NAME>` database (or the one named by `TEST_DATABASE_NAME`) and, for the test that turns billing off for an existing database, a second one with `_billing_switch` added to that name, so the user needs permission to create databases. The settings they run with are in `savannah/test_settings.py`.

The tests run with billing on or off, as `BILLING_ENABLED` says, and each run skips the tests that describe the other mode. Run them both ways before changing anything that touches billing:

```
./env/bin/pytest
BILLING_ENABLED=false ./env/bin/pytest
```

With billing off they pass without `requirements-billing.txt` installed, which is how GitHub Actions runs them.

### Writing tests that need billing

A test that describes only one of the two modes says so with a marker, and the run for the other mode skips it:

```
@pytest.mark.billing_on
def test_community_without_a_plan_is_limited(globex): ...

@pytest.mark.billing_off
def test_every_community_is_unlimited(globex): ...
```

A test without a marker has to pass both ways. Remember that with billing off no community has plan limits and there are no `/billing/` URLs.

The `billing` and `djstripe` packages cannot be imported when dj-stripe is not installed, and pytest imports every test module before it skips anything. So do not import them at the top of a test module. Either import them inside the test or fixture that uses them, with the `billing_on` marker on it, or, for a module that is about billing throughout, start the module with:

```
import pytest

pytest.importorskip("djstripe")
pytestmark = pytest.mark.billing_on

from billing.models import Management  # after importorskip
```

## Changing the requirements

`requirements.in` lists the packages Savannah uses directly. `requirements.txt` is compiled from it for Python 3.8 and pins every package that gets installed, together with the hashes of the files pip is allowed to download for it. `requirements-billing.in` and `requirements-billing.txt` do the same for what billing adds (dj-stripe and stripe), and `requirements-dev.in` and `requirements-dev.txt` for the test tools. The compiled files are for Linux and macOS: `--python-platform linux` leaves out packages that are only needed on Windows.

To add, remove or change a package, edit the `.in` file and compile again with [uv](https://docs.astral.sh/uv/). Compile `requirements.txt` first, because the other two take the versions of the packages they share from it:

```
uv pip compile requirements.in --python-version 3.8 --python-platform linux --generate-hashes --exclude-newer 7d -o requirements.txt
uv pip compile requirements-billing.in --python-version 3.8 --python-platform linux --generate-hashes --exclude-newer 7d -o requirements-billing.txt
uv pip compile requirements-dev.in --python-version 3.8 --python-platform linux --generate-hashes --exclude-newer 7d -o requirements-dev.txt
```

This leaves every other package at the version that is already pinned. Add `--upgrade-package <name>` to move one package to its newest allowed version, or `--upgrade` to move all of them. Commit the `.in` and the `.txt` files together.

`--exclude-newer 7d` ignores releases that are less than a week old, so that a release which turns out to be broken or malicious has time to be noticed and withdrawn before it can be locked.

Because the compiled files carry hashes, pip refuses to install a package that is not listed in them, so do not edit them by hand. The one thing pip still downloads without a pin is the setuptools it uses in a throwaway environment to build the few packages that are only published as source.
