from django.db import migrations
from django.utils import timezone


def start_collection(apps, schema_editor):
    for name in ('platform', 'requests'):
        apps.get_model('operations', 'CollectionCoverage').objects.using(schema_editor.connection.alias).get_or_create(
            name=name, defaults={'started_at': timezone.now()})


class Migration(migrations.Migration):
    dependencies = [('operations', '0001_initial')]
    operations = [migrations.RunPython(start_collection, migrations.RunPython.noop)]
