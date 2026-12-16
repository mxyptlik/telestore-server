from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0005_hashed_api_keys_upload_jobs'),
    ]

    operations = [
        migrations.AddField(
            model_name='storedfile',
            name='is_public',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='storedfile',
            name='public_expires_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
