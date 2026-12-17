"""Gmail SMTP. Error messages are written here; raw server replies are never passed on."""
import smtplib
import ssl
from email.message import EmailMessage

from ..config import settings


class MailError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


AUTH_FAILED = (
    "email_auth_failed",
    "The email provider rejected this account's app password. Reconnect the account.",
)


def _attempt_login(email: str, app_password: str) -> smtplib.SMTP:
    smtp = None
    try:
        smtp = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
        smtp.starttls(context=ssl.create_default_context())
    except (smtplib.SMTPException, OSError) as exc:
        if smtp:
            smtp.close()
        raise MailError("email_provider_unavailable", "Could not connect to the email provider.") from exc
    try:
        smtp.login(email, app_password)
        return smtp
    except smtplib.SMTPAuthenticationError as exc:
        smtp.close()
        raise MailError(*AUTH_FAILED) from exc
    except smtplib.SMTPServerDisconnected:
        # Gmail closes the connection, without a 535 reply, when an app password has been revoked.
        smtp.close()
        raise
    except (smtplib.SMTPException, OSError) as exc:
        smtp.close()
        raise MailError("email_provider_unavailable", "Could not connect to the email provider.") from exc


def _login(email: str, app_password: str) -> smtplib.SMTP:
    try:
        return _attempt_login(email, app_password)
    except smtplib.SMTPServerDisconnected:
        pass
    # One fresh retry, so a dropped connection is only read as a rejected password if it repeats.
    try:
        return _attempt_login(email, app_password)
    except smtplib.SMTPServerDisconnected as exc:
        raise MailError(*AUTH_FAILED) from exc


def verify(email: str, app_password: str) -> None:
    _login(email, app_password).close()


def send(email: str, app_password: str, message: EmailMessage) -> None:
    """Return only if the provider accepted the message for the recipient."""
    smtp = _login(email, app_password)
    try:
        smtp.send_message(message, from_addr=email)
    except smtplib.SMTPRecipientsRefused as exc:
        raise MailError("recipient_rejected", "The email provider refused the recipient address.") from exc
    except smtplib.SMTPServerDisconnected as exc:
        raise MailError(
            "delivery_unconfirmed",
            "The connection dropped before the provider confirmed the message. "
            "Check the Sent folder before retrying.",
        ) from exc
    except smtplib.SMTPResponseException as exc:
        raise MailError("email_rejected", f"The email provider rejected the message (SMTP {exc.smtp_code}).") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(
            "delivery_unconfirmed",
            "Sending was interrupted. Check the Sent folder before retrying.",
        ) from exc
    finally:
        smtp.close()
