from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0032_race_settlement'),
    ]

    operations = [
        migrations.CreateModel(
            name='TransactionChange',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created', models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='Datum a čas vzniku')),
                ('modified', models.DateTimeField(auto_now=True, db_index=True, verbose_name='Datum a čas poslední úpravy')),
                ('transaction_number', models.PositiveIntegerField(db_index=True)),
                ('transaction_created', models.DateTimeField()),
                ('change_type', models.CharField(choices=[('UPDATE', 'Úprava'), ('CANCEL', 'Storno')], max_length=10)),
                ('before', models.JSONField()),
                ('after', models.JSONField(blank=True, default=dict)),
                ('reason', models.TextField(blank=True, default='', verbose_name='Důvod')),
                ('author_name', models.CharField(max_length=255)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='transaction_changes', to=settings.AUTH_USER_MODEL)),
                ('author', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='made_transaction_changes', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ('-created', '-pk'),
            },
        ),
    ]