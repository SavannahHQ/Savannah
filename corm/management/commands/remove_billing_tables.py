from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.recorder import MigrationRecorder

# The apps that are loaded when billing is on.
BILLING_APPS = ("billing", "djstripe")

# Every table their migrations create. The apps are not loaded when this command
# runs, so the tables cannot be asked of them: tests/test_remove_billing_tables.py
# compares this list with their models whenever the tests run with billing on.
BILLING_TABLES = (
    "billing_management",
    "billing_organization",
    "djstripe_account",
    "djstripe_applicationfee",
    "djstripe_applicationfeerefund",
    "djstripe_balancetransaction",
    "djstripe_bankaccount",
    "djstripe_card",
    "djstripe_charge",
    "djstripe_countryspec",
    "djstripe_coupon",
    "djstripe_customer",
    "djstripe_dispute",
    "djstripe_djstripeinvoicedefaulttaxrate",
    "djstripe_djstripeinvoiceitemtaxrate",
    "djstripe_djstripeinvoicetotaltaxamount",
    "djstripe_djstripepaymentmethod",
    "djstripe_djstripesubscriptiondefaulttaxrate",
    "djstripe_djstripesubscriptionitemtaxrate",
    "djstripe_djstripeupcominginvoicetotaltaxamount",
    "djstripe_event",
    "djstripe_fileupload",
    "djstripe_idempotencykey",
    "djstripe_invoice",
    "djstripe_invoiceitem",
    "djstripe_paymentintent",
    "djstripe_paymentmethod",
    "djstripe_payout",
    "djstripe_plan",
    "djstripe_product",
    "djstripe_refund",
    "djstripe_scheduledqueryrun",
    "djstripe_session",
    "djstripe_setupintent",
    "djstripe_source",
    "djstripe_subscription",
    "djstripe_subscriptionitem",
    "djstripe_taxrate",
    "djstripe_transfer",
    "djstripe_transferreversal",
    "djstripe_upcominginvoice",
    "djstripe_usagerecord",
    "djstripe_webhookeventtrigger",
)


class Command(BaseCommand):
    help = (
        "Permanently removes the tables of the billing and dj-stripe apps, and the "
        "record of their migrations, from a PostgreSQL database that was used with "
        "BILLING_ENABLED on. Run it once after turning BILLING_ENABLED off. It "
        "cannot be undone."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--noinput",
            "--no-input",
            action="store_false",
            dest="interactive",
            help="Do not ask for confirmation. The tables are still listed.",
        )

    def handle(self, *args, **options):
        if apps.is_installed("billing"):
            raise CommandError(
                "BILLING_ENABLED is on, so the billing tables are in use. Set the "
                "environment variable BILLING_ENABLED=false before running this command."
            )
        if connection.vendor != "postgresql":
            # Elsewhere the tables could not be dropped in one statement that fails,
            # and undoes everything, when something else still depends on them.
            raise CommandError(
                "This command only supports PostgreSQL, and this database is "
                f"{connection.display_name}. Nothing was removed."
            )

        existing = set(connection.introspection.table_names())
        tables = [table for table in BILLING_TABLES if table in existing]
        migrations = MigrationRecorder(connection).migration_qs.filter(
            app__in=BILLING_APPS
        )
        if not tables and not migrations.exists():
            self.stdout.write("This database has no billing tables. Nothing to do.")
            return

        if tables:
            self.stdout.write("Removing these tables and everything in them:")
            for table in tables:
                self.stdout.write(f"  {table}")
        if options["interactive"]:
            self.stdout.write(
                "Organizations, plan assignments and the local copy of all Stripe data "
                "(customers, subscriptions, invoices) will be gone. Nothing changes in "
                "Stripe itself. The only way back is to restore a backup."
            )
            try:
                answer = input("Type 'yes' to continue, or anything else to cancel: ")
            except EOFError:
                answer = ""
            if answer != "yes":
                raise CommandError("Cancelled. Nothing was removed.")

        # One statement, so that the foreign keys between these tables do not get in
        # the way, and without CASCADE, so that PostgreSQL refuses if a table, view
        # or anything else outside the list depends on one of them.
        drop_tables = "DROP TABLE " + ", ".join(
            connection.ops.quote_name(table) for table in tables
        )
        try:
            with transaction.atomic():
                if tables:
                    with connection.cursor() as cursor:
                        cursor.execute(drop_tables)
                migrations.delete()
        except DatabaseError as error:
            raise CommandError(
                f"Nothing was removed, because the database refused:\n{error}"
            ) from error

        self.stdout.write(
            self.style.SUCCESS(
                f"Removed {len(tables)} billing tables and the record of their migrations."
            )
        )
        prefixes = tuple(f"{app}_" for app in BILLING_APPS)
        others = [
            table
            for table in connection.introspection.table_names()
            if table.startswith(prefixes)
        ]
        if others:
            self.stdout.write(
                self.style.WARNING(
                    "These tables have a similar name and were left in place, because "
                    "this version of Savannah did not create them:"
                )
            )
            for table in others:
                self.stdout.write(f"  {table}")
