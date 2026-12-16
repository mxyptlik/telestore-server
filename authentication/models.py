from django.db import models
from django.conf import settings


class AccountSession(models.Model):
    session = models.OneToOneField('sessions.Session', primary_key=True, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
