import logging
import typing

from django.template.loader import render_to_string

from orienteering_accounts.core.utils import emails as email_utils
from orienteering_accounts.transport.trips import Trip

logger = logging.getLogger(__name__)


def send_vehicles(trip: Trip) -> typing.Tuple[int, typing.List[str], typing.List[str]]:
    """
    Sends everybody their vehicle. A family with one address gets one e-mail for a vehicle.
    Returns also who has no address and to whom the sending failed.
    """
    trip.vehicles.update(is_announced=True)
    sent, without_email, failed = 0, [], []
    for vehicle in trip.vehicles.all():
        recipients = {}
        for ride in vehicle.crew:
            if ride.account and ride.account.email:
                recipients.setdefault(ride.account.email.lower(), (ride.account.email, ride.name))
            else:
                without_email.append(ride.name)
        html_content = render_to_string('emails/transport_vehicle.html', {'trip': trip, 'vehicle': vehicle})
        for recipient, name in recipients.values():
            try:
                email_utils.send_email(
                    recipient_list=[recipient],
                    subject=f'{trip.date.strftime("%d.%m.%Y")} {trip.name} - doprava',
                    html_content=html_content,
                )
                sent += 1
            except Exception:
                logger.exception(f'Failed to send the vehicle {vehicle.pk}')
                failed.append(name)
    return sent, without_email, failed
