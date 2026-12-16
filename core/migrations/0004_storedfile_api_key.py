from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0003_storedfile_backup_message_id_storedfile_message_id'),
    ]

    operations = [
        migrations.AddField(
            model_name='storedfile',
            name='api_key',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='uploaded_files', to='core.apikey'),
        ),
    ]
