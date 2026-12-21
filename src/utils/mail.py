import logging
import smtplib
import ssl
from email.message import EmailMessage

from src.utils.settings import settings


def send_email(address, purpose, token):
    message = EmailMessage()
    message["To"] = address
    message["From"] = settings.MAIL_FROM
    message["Subject"] = f"PlanWise AI - {purpose}"
    message.set_content(
        f"Your single-use {purpose} code expires in 30 minutes.\n\n{token}"
    )
    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if settings.SMTP_USER:
                smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            smtp.send_message(message)
    except OSError:
        logging.getLogger(__name__).error("Mail delivery failed for %s", purpose)
