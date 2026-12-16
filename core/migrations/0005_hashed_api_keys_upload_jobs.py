from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import hashlib


def hash_existing_keys(apps, schema_editor):
    APIKey = apps.get_model('core', 'APIKey')
    for api_key in APIKey.objects.exclude(key__isnull=True).exclude(key=''):
        raw_key = api_key.key
        api_key.key_hash = hashlib.sha256(raw_key.encode('utf-8')).hexdigest()
        api_key.prefix = raw_key[:8]
        api_key.last_four = raw_key[-4:]
        api_key.key = None
        api_key.save(update_fields=['key', 'key_hash', 'prefix', 'last_four'])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0004_storedfile_api_key'),
    ]

    operations = [
        migrations.AlterField(
            model_name='apikey',
            name='key',
            field=models.CharField(blank=True, max_length=64, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='apikey',
            name='key_hash',
            field=models.CharField(blank=True, max_length=64, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='apikey',
            name='prefix',
            field=models.CharField(blank=True, max_length=12),
        ),
        migrations.AddField(
            model_name='apikey',
            name='last_four',
            field=models.CharField(blank=True, max_length=4),
        ),
        migrations.RunPython(hash_existing_keys, migrations.RunPython.noop),
        migrations.CreateModel(
            name='UploadJob',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('original_filename', models.CharField(max_length=255)),
                ('mime_type', models.CharField(max_length=100)),
                ('size_bytes', models.BigIntegerField()),
                ('staged_path', models.CharField(max_length=1024)),
                ('task_id', models.CharField(blank=True, db_index=True, max_length=255)),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('processing', 'Processing'), ('success', 'Success'), ('failed', 'Failed')], default='pending', max_length=20)),
                ('error_message', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('api_key', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='upload_jobs', to='core.apikey')),
                ('channel', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='upload_jobs', to='core.telegramchannel')),
                ('stored_file', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='upload_jobs', to='core.storedfile')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='upload_jobs', to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
