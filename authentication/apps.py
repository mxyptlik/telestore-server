from django.apps import AppConfig


class AuthenticationConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'authentication'

    def ready(self):
        from django.contrib.auth.signals import user_logged_in
        from .sessions import index_session

        user_logged_in.connect(index_session, dispatch_uid='authentication.index_session')
