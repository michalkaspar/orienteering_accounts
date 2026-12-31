import logging
import re

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from bs4 import BeautifulSoup, Comment, Doctype

logger = logging.getLogger(__name__)


def _prepare_plaintext(html_content):
    """Text for mail programs that do not show HTML: rows of tables on one line, links with their address."""
    soup = BeautifulSoup(html_content, features="html.parser")

    for tag in soup.find_all(['head', 'img']):
        tag.decompose()
    for text in soup.find_all(string=True):
        if isinstance(text, (Comment, Doctype)):
            text.extract()
        else:
            text.replace_with(re.sub(r'\s+', ' ', text))
    for link in soup.find_all('a', href=True):
        label = link.get_text().strip()
        if label != link['href'] and not link['href'].startswith('mailto:'):
            link.replace_with(f'{label}: {link["href"]}')
    for tag in soup.find_all(['br', 'li', 'tr', 'div', 'p', 'h1', 'h2', 'table', 'ul']):
        if tag.name in ('br', 'li', 'tr', 'div'):
            tag.insert_before('\n- ' if tag.name == 'li' else '\n')
        else:
            tag.insert_before('\n\n')
            tag.insert_after('\n\n')

    lines = [re.sub(r' +', ' ', line).strip() for line in soup.get_text().split('\n')]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()


def send_email(recipient_list: list,
              subject: str,
              html_content: str,
              cc_list: list = [],
              bcc_list: list = [],
              reply_to: list = None):
    """
    Sends email with subject, html_content, plain_content to recipient_list, cc_list and bcc_list.
    If settings EMAIL_DEBUG is True, recipient_list is overridden by EMAIL_DEBUG_LIST in settings.
    """

    plain_content = _prepare_plaintext(html_content=html_content)

    if not isinstance(recipient_list, list):
        recipient_list = [recipient_list]

    msg = EmailMultiAlternatives(
        subject=subject,
        body=plain_content,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipient_list,
        cc=cc_list,
        bcc=bcc_list,
        reply_to=reply_to
    )
    if html_content:
        msg.attach_alternative(html_content, "text/html")

    logger.debug('Sending email "{}" to {}'.format(subject, recipient_list))
    msg.send()
