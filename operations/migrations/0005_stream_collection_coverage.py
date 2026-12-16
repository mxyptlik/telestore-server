from django.db import migrations
from django.utils import timezone


def start_stream_collection(apps, schema_editor):
    apps.get_model('operations', 'CollectionCoverage').objects.using(schema_editor.connection.alias).get_or_create(
        name='streams', defaults={'started_at': timezone.now()})


class Migration(migrations.Migration):
    dependencies = [('operations', '0004_streamminute')]
    operations = [migrations.RunPython(start_stream_collection, migrations.RunPython.noop)]
