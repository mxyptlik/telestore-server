import django.db.models.deletion
from django.db import migrations, models


def refuse_to_drop_part_receipts(apps, schema_editor):
    receipts = apps.get_model('operations', 'CommandReceipt').objects.using(schema_editor.connection.alias)
    if receipts.filter(part__isnull=False).exists():
        raise RuntimeError('Part-retry receipts exist. They are audit records and cannot be represented without the '
                           'part column; export and remove them deliberately before reversing this migration.')


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0025_existing_files_become_one_part'),
        ('operations', '0005_stream_collection_coverage'),
    ]

    operations = [
        migrations.AlterField(
            model_name='commandreceipt',
            name='job',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='core.uploadjob'),
        ),
        migrations.AddField(
            model_name='commandreceipt',
            name='part',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name='owner_commands', to='core.storedfilepart'),
        ),
        migrations.AddConstraint(
            model_name='commandreceipt',
            constraint=models.CheckConstraint(
                condition=models.Q(('job__isnull', False), ('part__isnull', True))
                | models.Q(('job__isnull', True), ('part__isnull', False)),
                name='ops_command_one_target'),
        ),
        # Last, so a reversal checks before it changes anything.
        migrations.RunPython(migrations.RunPython.noop, refuse_to_drop_part_receipts),
    ]
