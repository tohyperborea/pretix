from django.core.management.base import BaseCommand, CommandError
from django_scopes import scopes_disabled

from pretix.base.models import Event, Organizer

from pretix_sideburn_core.allowlist_sync import sync_allowlists


class Command(BaseCommand):
    help = (
        "Backfill Sideburn allowlist entries from past paid admission tickets "
        "(Item.admission) on ended events with the Sideburn Core plugin."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--organizer",
            metavar="SLUG",
            help="Limit to one organizer slug.",
        )
        parser.add_argument(
            "--event",
            metavar="SLUG",
            help="Limit to one event slug (requires --organizer).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many entries would be created without writing.",
        )

    def handle(self, *args, **options):
        organizer_slug = options.get("organizer")
        event_slug = options.get("event")
        dry_run = options.get("dry_run")

        with scopes_disabled():
            organizer = None
            event = None
            if organizer_slug:
                try:
                    organizer = Organizer.objects.get(slug=organizer_slug)
                except Organizer.DoesNotExist as exc:
                    raise CommandError(f"Unknown organizer: {organizer_slug}") from exc
            if event_slug:
                if not organizer:
                    raise CommandError("--event requires --organizer.")
                try:
                    event = Event.objects.get(organizer=organizer, slug=event_slug)
                except Event.DoesNotExist as exc:
                    raise CommandError(
                        f"Unknown event: {organizer_slug}/{event_slug}"
                    ) from exc

            created = sync_allowlists(
                organizer=organizer, event=event, dry_run=dry_run
            )

        noun = "entry" if created == 1 else "entries"
        if dry_run:
            self.stdout.write(f"Would create {created} allowlist {noun}.")
        else:
            self.stdout.write(
                self.style.SUCCESS(f"Created {created} allowlist {noun}.")
            )
