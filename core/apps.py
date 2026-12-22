from django.apps import AppConfig
from django.utils.module_loading import autodiscover_modules


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    def ready(self):
        # Every app's invariant_monitors.py adds to the one monitor registry.
        autodiscover_modules('invariant_monitors')
