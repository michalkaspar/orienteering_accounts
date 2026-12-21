from datetime import date

from django.db import migrations


def set_up_2027(apps, schema_editor):
    MembershipSeason = apps.get_model('account', 'MembershipSeason')
    PaymentPeriod = apps.get_model('account', 'PaymentPeriod')

    # What was written in the code and in the e-mail until now. Races of 2026 billed after New Year still need it.
    MembershipSeason.objects.get_or_create(year=2026, defaults=dict(
        youth_max_age=20, youth_fee=5000, adult_fee=2000, inactive_adult_fee=None, half_fee=2500,
        extra_section_fee_youth=200, extra_section_fee_ob_mtbo=200, extra_section_fee_other=200,
        payment_deadline=date(2026, 2, 20), emails_from=date(2026, 1, 1),
    ))
    # Fees decided by the committee (letter from 18 December 2026). To be confirmed: half_fee and extra_section_fee_*.
    MembershipSeason.objects.get_or_create(year=2027, defaults=dict(
        youth_max_age=18, youth_fee=5500, adult_fee=3000, inactive_adult_fee=1500, half_fee=2750,
        extra_section_fee_youth=250, extra_section_fee_ob_mtbo=400, extra_section_fee_other=250,
        payment_deadline=date(2027, 2, 15), emails_from=date(2027, 1, 4),
    ))

    # Members who paid for 2026 keep their ORIS rights until the end of February, as in the following years
    PaymentPeriod.objects.filter(date_to=date(2026, 12, 31)).update(date_to=date(2027, 2, 28))


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0029_membership_seasons'),
    ]

    operations = [
        migrations.RunPython(set_up_2027, migrations.RunPython.noop),
    ]
