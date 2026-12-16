from django.db import migrations, models
from django.db.models.functions import Lower, Trim


def check_existing_email_collisions(apps, schema_editor):
    users = apps.get_model('core', 'User').objects.using(schema_editor.connection.alias)
    collisions = (
        users.exclude(email__regex=r'^\s*$')
        .annotate(normalized=Lower(Trim('email')))
        .values('normalized')
        .annotate(accounts=models.Count('pk'))
        .filter(accounts__gt=1)
    )
    if collisions.exists():
        raise RuntimeError(
            'Resolve duplicate normalized account emails before migrating. '
            'Review ownership privately before changing any account.'
        )


class Migration(migrations.Migration):
    dependencies = [('core', '0019_register_room_backup_destinations')]
    operations = [
        migrations.RunPython(check_existing_email_collisions, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='user',
            constraint=models.UniqueConstraint(
                Lower(Trim('email')),
                condition=~models.Q(email__regex=r'^\s*$'),
                name='core_user_normalized_email_unique',
            ),
        ),
    ]
