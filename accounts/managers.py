from django.contrib.auth.models import UserManager


class StaffManager(UserManager):

    def create_superuser(self, username, email=None, password=None, **extra):
        """A superuser runs the system, so gets the administrator role."""

        extra.setdefault('role', 'ADMIN')
        return super().create_superuser(username, email, password, **extra)
