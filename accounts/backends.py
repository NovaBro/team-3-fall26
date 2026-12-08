from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import User


class EmailOrUsernameBackend(ModelBackend):
    """Log in with a username or the email address on the account.

    Everything else is the normal ModelBackend, so a wrong password and an
    unconfirmed account still get the same error (#210).
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username and "@" in username:
            if not User.objects.filter(username=username).exists():
                # Sign-up keeps emails unique; if old data has a duplicate,
                # don't guess which account was meant.
                matches = list(User.objects.filter(email__iexact=username)[:2])
                if len(matches) == 1:
                    username = matches[0].username
        return super().authenticate(
            request, username=username, password=password, **kwargs
        )
