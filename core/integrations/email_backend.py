"""SMTP delivery with a DEBUG console echo for local testing."""

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.backends.console import EmailBackend as ConsoleEmailBackend
from django.core.mail.backends.smtp import EmailBackend as SmtpEmailBackend


class DebugAwareEmailBackend(BaseEmailBackend):
    """Send through SMTP when configured; also print to the console when DEBUG."""

    def send_messages(self, email_messages):
        messages = list(email_messages)
        if not messages:
            return 0
        sent = 0
        if settings.EMAIL_CONFIGURED:
            sent = SmtpEmailBackend(fail_silently=self.fail_silently).send_messages(messages)
        if settings.DEBUG:
            ConsoleEmailBackend(fail_silently=self.fail_silently).send_messages(messages)
            if not settings.EMAIL_CONFIGURED:
                sent = len(messages)
        return sent
