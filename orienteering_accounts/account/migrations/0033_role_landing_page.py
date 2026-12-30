from django.db import migrations, models


def keep_account_list_for_roles_that_see_it(apps, schema_editor):
    """Until now everyone with a right to the account list landed on it. Keep that."""
    Role = apps.get_model('account', 'Role')
    Role.objects.filter(
        permissions__code__in=['view_account', 'view_account_list']
    ).update(landing_page='accounts')


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0032_race_settlement'),
    ]

    operations = [
        migrations.AddField(
            model_name='role',
            name='landing_page',
            field=models.CharField(choices=[('my_account', 'Moje konto'), ('accounts', 'Účty'), ('events', 'Události'), ('club_events', 'Akce a přihlášky')], default='my_account', help_text='Kam se člen s touto rolí dostane po přihlášení. Bez práva na zvolenou stránku skončí na svém kontě.', max_length=32, verbose_name='Úvodní stránka'),
        ),
        migrations.RunPython(keep_account_list_for_roles_that_see_it, migrations.RunPython.noop),
    ]
