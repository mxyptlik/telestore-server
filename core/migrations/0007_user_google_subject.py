from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('core', '0006_storedfile_sharing')]
    operations = [migrations.AddField(
        model_name='user', name='google_subject',
        field=models.CharField(max_length=255, unique=True, null=True, blank=True),
    )]
