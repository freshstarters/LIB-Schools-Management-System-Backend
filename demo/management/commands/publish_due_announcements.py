"""Publish any scheduled Gojo announcements whose scheduled_for timestamp has passed."""

from django.core.management.base import BaseCommand

from demo.tasks import publish_due_announcements


class Command(BaseCommand):
    help = "Publish due scheduled announcements."

    def handle(self, *args, **options):
        result = publish_due_announcements()
        self.stdout.write(f"Published {result['published']} due announcement(s).")
