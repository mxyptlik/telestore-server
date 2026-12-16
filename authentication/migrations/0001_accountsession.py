from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.db import migrations, models
from django.utils import timezone


def index_existing_sessions(apps, schema_editor):
    alias = schema_editor.connection.alias
    session = apps.get_model('sessions', 'Session')
    user = apps.get_model(settings.AUTH_USER_MODEL)
    mapping = apps.get_model('authentication', 'AccountSession')
    decoder = SessionStore()
    for key, data in session.objects.using(alias).filter(expire_date__gt=timezone.now()).values_list(
            'session_key', 'session_data').iterator(chunk_size=500):
        owner = decoder.decode(data).get('_auth_user_id')
        if owner and user.objects.using(alias).filter(pk=owner).exists():
            mapping.objects.using(alias).get_or_create(session_id=key, defaults={'user_id': owner})


class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL), ('sessions', '0001_initial')]
    operations = [
        migrations.CreateModel(name='AccountSession', fields=[
            ('session', models.OneToOneField(primary_key=True, serialize=False, on_delete=models.CASCADE,
                                             to='sessions.session')),
            ('user', models.ForeignKey(on_delete=models.CASCADE, to=settings.AUTH_USER_MODEL)),
        ]),
        migrations.RunPython(index_existing_sessions, migrations.RunPython.noop),
    ]
