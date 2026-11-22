import importlib.util

import psycopg2
import pytest

from django.apps import apps
from django.conf import settings as django_settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.recorder import MigrationRecorder

from corm.management.commands.remove_billing_tables import (
    BILLING_APPS,
    BILLING_TABLES,
)
from corm.models import Community

from conftest import run_python

pytestmark = pytest.mark.django_db

BILLING_INSTALLED = importlib.util.find_spec("djstripe") is not None


@pytest.mark.billing_on
def test_remove_billing_tables_refuses_while_billing_is_on(acme):
    """The command does nothing to an installation that uses billing."""
    with pytest.raises(CommandError, match="BILLING_ENABLED is on"):
        call_command("remove_billing_tables", interactive=False)

    assert "billing_management" in connection.introspection.table_names()


@pytest.mark.billing_on
def test_command_knows_every_table_of_the_billing_apps():
    """The list in the command is what the models of billing and dj-stripe use."""
    tables = {
        model._meta.db_table
        for app in BILLING_APPS
        for model in apps.get_app_config(app).get_models(include_auto_created=True)
    }

    assert set(BILLING_TABLES) == tables


def billing_migrations():
    return MigrationRecorder(connection).migration_qs.filter(app__in=BILLING_APPS)


@pytest.mark.billing_off
class TestRemoveBillingTables:
    @pytest.fixture
    def leftover_tables(self, acme):
        """What billing leaves behind: tables that refer to a community, and their migrations."""
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE djstripe_subscription (id serial PRIMARY KEY)")
            cursor.execute(
                "CREATE TABLE billing_management ("
                " id serial PRIMARY KEY,"
                " community_id integer NOT NULL UNIQUE REFERENCES corm_community (id)"
                "  DEFERRABLE INITIALLY DEFERRED,"
                " subscription_id integer REFERENCES djstripe_subscription (id)"
                "  DEFERRABLE INITIALLY DEFERRED)"
            )
            cursor.execute(
                "INSERT INTO billing_management (community_id) VALUES (%s)",
                [acme.community.pk],
            )
        # The row was written long ago: no foreign key check on it is still pending.
        connection.check_constraints()
        recorder = MigrationRecorder(connection)
        recorder.record_applied("billing", "0001_initial")
        recorder.record_applied("djstripe", "0001_initial")

    def test_community_cannot_be_deleted_before(self, acme, leftover_tables):
        """The leftover tables still hold on to the community."""
        with pytest.raises(IntegrityError), transaction.atomic():
            acme.community.delete()
            connection.check_constraints()

    def test_removes_tables_and_migration_records(self, acme, leftover_tables):
        """Afterwards nothing of billing is left and the community can be deleted."""
        call_command("remove_billing_tables", interactive=False)

        tables = connection.introspection.table_names()
        assert "billing_management" not in tables
        assert "djstripe_subscription" not in tables
        assert "corm_community" in tables
        assert not billing_migrations().exists()
        acme.community.delete()
        connection.check_constraints()
        assert not Community.objects.filter(name="Acme").exists()

    def test_lists_the_tables_even_when_not_asking(self, leftover_tables, capsys):
        """With --noinput the tables that go are still named."""
        call_command("remove_billing_tables", interactive=False)

        output = capsys.readouterr().out
        assert "  billing_management\n" in output
        assert "  djstripe_subscription\n" in output

    def test_leaves_and_reports_other_tables_with_a_similar_name(
        self, leftover_tables, capsys
    ):
        """Only the tables in the command's list go. Others named like them are reported."""
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE billing_reports_custom (id serial)")
            cursor.execute("CREATE TABLE djstripe_apikey (id serial)")

        call_command("remove_billing_tables", interactive=False)

        removing, left = capsys.readouterr().out.split("were left in place")
        assert "billing_reports_custom" not in removing
        assert "djstripe_apikey" not in removing
        assert "  billing_reports_custom\n" in left
        assert "  djstripe_apikey\n" in left
        tables = connection.introspection.table_names()
        assert "billing_reports_custom" in tables
        assert "djstripe_apikey" in tables
        assert "billing_management" not in tables

    def test_reports_nothing_left_when_all_is_removed(self, leftover_tables, capsys):
        """Without such tables there is no notice."""
        call_command("remove_billing_tables", interactive=False)

        assert "left in place" not in capsys.readouterr().out

    @pytest.mark.parametrize(
        "dependent",
        [
            (
                "CREATE TABLE finance_notes ("
                " management_id integer REFERENCES billing_management (id))"
            ),
            "CREATE VIEW finance_subscriptions AS SELECT id FROM djstripe_subscription",
        ],
    )
    def test_refuses_when_something_else_depends_on_the_tables(
        self, leftover_tables, dependent
    ):
        """A table or view of somebody else's is not broken: nothing at all is removed."""
        with connection.cursor() as cursor:
            cursor.execute(dependent)

        with pytest.raises(CommandError, match="Nothing was removed") as refusal:
            call_command("remove_billing_tables", interactive=False)

        tables = connection.introspection.table_names(include_views=True)
        assert "finance_" in str(refusal.value)
        assert "billing_management" in tables
        assert "djstripe_subscription" in tables
        assert billing_migrations().count() == 2

    def test_asks_before_removing(self, leftover_tables, monkeypatch):
        """Any answer but yes leaves the database as it was."""
        monkeypatch.setattr("builtins.input", lambda prompt: "no")

        with pytest.raises(CommandError, match="Nothing was removed"):
            call_command("remove_billing_tables")

        assert "billing_management" in connection.introspection.table_names()
        assert billing_migrations().count() == 2

    def test_cancels_when_nobody_can_answer(self, leftover_tables, monkeypatch):
        """Run without a terminal and without --noinput, it removes nothing."""

        def no_terminal(prompt):
            raise EOFError

        monkeypatch.setattr("builtins.input", no_terminal)

        with pytest.raises(CommandError, match="Nothing was removed"):
            call_command("remove_billing_tables")

        assert "billing_management" in connection.introspection.table_names()

    def test_only_runs_on_postgresql(self, leftover_tables, monkeypatch):
        """On another database it stops before touching anything."""
        monkeypatch.setattr(connection, "vendor", "sqlite")

        with pytest.raises(CommandError, match="only supports PostgreSQL"):
            call_command("remove_billing_tables", interactive=False)

    def test_does_nothing_without_billing_tables(self, acme, capsys):
        """A database that never had billing is left alone."""
        call_command("remove_billing_tables", interactive=False)

        assert "Nothing to do" in capsys.readouterr().out


@pytest.mark.skipif(not BILLING_INSTALLED, reason="needs dj-stripe to build the tables")
class TestSwitchingAnExistingDatabase:
    """A database built with billing on, then run with billing off.

    Each step is a `manage.py` process with BILLING_ENABLED set the way an
    administrator would set it, against a database of its own.
    """

    CREATE_DATA = (
        "from django.contrib.auth.models import User\n"
        "from billing.models import Management, Organization\n"
        "from corm.models import Community\n"
        "owner = User.objects.create_user('olivia')\n"
        "community = Community.objects.create(name='Acme', owner=owner)\n"
        "organization = Organization.objects.create(name='Acme Inc', email='a@example.com')\n"
        "Management.objects.create(org=organization, community=community)\n"
    )
    LIST_TABLES = (
        "from django.db import connection\n"
        "print(connection.introspection.table_names())\n"
    )
    DELETE_COMMUNITY = (
        "from corm.models import Community\n"
        "Community.objects.get(name='Acme').delete()\n"
    )

    @pytest.fixture
    def database(self):
        default = django_settings.DATABASES["default"]
        name = f"{connection.settings_dict['NAME']}_billing_switch"
        server = psycopg2.connect(
            dbname="postgres",
            host=default["HOST"],
            port=default["PORT"],
            user=default["USER"],
            password=default["PASSWORD"],
        )
        server.autocommit = True
        with server.cursor() as cursor:
            cursor.execute(f'DROP DATABASE IF EXISTS "{name}"')
            cursor.execute(f'CREATE DATABASE "{name}"')
        yield name
        with server.cursor() as cursor:
            cursor.execute(f'DROP DATABASE "{name}"')
        server.close()

    def test_switch(self, database):
        """Deleting a community fails until the command has run, and works after it."""

        def manage(*command, billing):
            return run_python(
                "manage.py",
                *command,
                DATABASE_NAME=database,
                BILLING_ENABLED="true" if billing else "false",
            )

        assert manage("migrate", billing=True).returncode == 0
        assert manage("shell", "-c", self.CREATE_DATA, billing=True).returncode == 0

        # Switched off, the community cannot be deleted and the command is needed.
        blocked = manage("shell", "-c", self.DELETE_COMMUNITY, billing=False)
        assert blocked.returncode != 0
        assert "IntegrityError" in blocked.stderr
        assert "billing_management" in blocked.stderr

        refused = manage("remove_billing_tables", "--noinput", billing=True)
        assert refused.returncode != 0
        assert "BILLING_ENABLED is on" in refused.stderr

        removed = manage("remove_billing_tables", "--noinput", billing=False)
        assert removed.returncode == 0, removed.stderr
        remaining = manage("shell", "-c", self.LIST_TABLES, billing=False).stdout
        assert "corm_community" in remaining
        assert "billing_" not in remaining
        assert "djstripe_" not in remaining

        assert (
            manage("shell", "-c", self.DELETE_COMMUNITY, billing=False).returncode == 0
        )
        migrate = manage("migrate", billing=False)
        assert migrate.returncode == 0
        assert "No migrations to apply" in migrate.stdout
        check = manage("makemigrations", "--check", "--dry-run", billing=False)
        assert check.returncode == 0, check.stdout

        # Billing can be turned on again later: its migrations build empty tables.
        again = manage("migrate", billing=True)
        assert again.returncode == 0, again.stderr
        assert "Applying billing.0001_initial" in again.stdout
