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

- To run your own Savannah without billing, turn it off. Nothing more needs to be installed.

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

Once logged in you will need to go to the Django admin (http://localhost:8000/admin) and create a new `Community` record.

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
