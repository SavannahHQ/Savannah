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

- To run with billing, also install its requirements and give dj-stripe your Stripe keys in your settings module. `migrate`, `runserver` and every other command stop with dj-stripe's `Could not find a Stripe API key` until `STRIPE_TEST_SECRET_KEY` or `STRIPE_LIVE_SECRET_KEY`, `STRIPE_LIVE_MODE` and `DJSTRIPE_WEBHOOK_SECRET` are set. The billing pages also read `STRIPE_SECRET_KEY`, `STRIPE_PUBLIC_KEY` and `STRIPE_PRODUCT_ID`.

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

### Tagging data

You can create `Tags` for your members and conversations from the Django admin interface. If you specify keywords for your tag, all imported conversations will be checked for those keywords and, if found, that `Tag` will be automatically applied to them.

Some useful tags to consider are `thankful` with keywords `thanks, thank you`, and `greeting` with keywords `welcome, hello, hi`.

To auto-tag conversations & contributions, run:
```
./env/bin/python manage.py tag_conversations
./env/bin/python manage.py tag_contributions
```

### Bots

Members with the Bot role are left out of reports and suggestions. Savannah marks a member as a Bot when it is sure the account is one:

- the service says so: GitHub's `type` of `Bot`, GitLab's `bot` flag, Slack's `is_bot` and Discord's `bot` flag;
- the account name can only belong to a bot: on GitHub and GitLab, app accounts ending in `[bot]`, such as `dependabot[bot]`, and GitLab's access token users, such as `project_42_bot_…`; on Slack, its own Slackbot (user `USLACKBOT`);
- one of the member's identities, or the member's name, is in the community's **Known bots** list.

A name that merely ends in "bot" is not enough, because people are called Talbot and Abbot. Add bots that Savannah cannot recognise, such as a project's own bot account, to the list.

The Known bots list is on the community's Edit page, one account name per line, up to 500 names. Names match in full, ignoring case and spaces around them. New communities start with `codecov-commenter`, `dependabot`, `github-actions`, `renovate` and `slackbot`.

Detection only turns Community members into Bots. It never changes Staff members, and it never changes a role a manager has set by hand on the member's Edit page. That turns off **Auto Update Role** in the member's settings, which also stops a staff company changing the role; turn it back on to let Savannah manage the role again. When two members are merged, a role set by hand on either of them is kept.

Members imported before their account was recognised, or before a name was added to the list, are marked by:

```
./env/bin/python manage.py mark_bots [--community ID] [--dry-run]
```

It lists each member it marks; `--dry-run` lists them without changing anything. It changes the members in bulk, so it sends no `Member.updated` webhooks; members marked during an import still send them. Without `--community` it runs for every active community. Run it every night, before `make_suggestions`.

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
