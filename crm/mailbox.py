import imaplib
import re
import smtplib
import ssl
from contextlib import contextmanager
from datetime import timezone as datetime_timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from html import unescape

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.utils import timezone
from django.utils.html import strip_tags

from .models import MailAccount


class MailError(Exception):
    pass


class MailNotSentError(MailError):
    pass


def definitely_not_sent(error):
    return isinstance(error, MailNotSentError) or isinstance(error.__cause__, (
        smtplib.SMTPAuthenticationError, smtplib.SMTPConnectError,
        smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError,
    ))


def cipher():
    if not settings.MAIL_CREDENTIAL_ENCRYPTION_KEY:
        raise MailError("Mailbox encryption is not configured. Ask your administrator to set MAIL_CREDENTIAL_ENCRYPTION_KEY or the key file.")
    try:
        return Fernet(settings.MAIL_CREDENTIAL_ENCRYPTION_KEY.encode())
    except (ValueError, TypeError) as exc:
        raise MailError("The mailbox encryption key is invalid.") from exc


def credentials(user):
    try:
        account = MailAccount.objects.get(user=user)
    except MailAccount.DoesNotExist as exc:
        raise MailError("Connect your mailbox first.") from exc
    try:
        password = cipher().decrypt(bytes(account.encrypted_password)).decode()
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise MailError("Unable to decrypt mailbox credentials; check the encryption key or reconnect.") from exc
    return account, password


def tls_context():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def server_settings(account=None):
    return {
        "imap_host": account.imap_host if account and account.imap_host else settings.MAIL_IMAP_HOST,
        "imap_port": account.imap_port if account and account.imap_port else settings.MAIL_IMAP_PORT,
        "smtp_host": account.smtp_host if account and account.smtp_host else settings.MAIL_SMTP_HOST,
        "smtp_port": account.smtp_port if account and account.smtp_port else settings.MAIL_SMTP_PORT,
    }


@contextmanager
def imap_connection(email, password, host, port):
    try:
        with imaplib.IMAP4_SSL(host, port,
                               ssl_context=tls_context(), timeout=20) as connection:
            connection.login(email, password)
            yield connection
    except (imaplib.IMAP4.error, OSError, UnicodeError) as exc:
        raise MailError("IMAP connection failed. Check your mailbox credentials and server settings.") from exc


@contextmanager
def smtp_connection(email, password, host, port):
    try:
        with smtplib.SMTP_SSL(host, port,
                              context=tls_context(), timeout=20) as connection:
            connection.login(email, password)
            yield connection
    except (smtplib.SMTPException, OSError, UnicodeError) as exc:
        raise MailError("SMTP connection or sending failed. Check your mailbox credentials and server settings.") from exc


def test_connection(email, password, imap_host, imap_port, smtp_host, smtp_port):
    with imap_connection(email, password, imap_host, imap_port) as connection:
        select_inbox(connection)
    with smtp_connection(email, password, smtp_host, smtp_port):
        pass


def connect(user, email, password, imap_host, imap_port, smtp_host, smtp_port):
    encryption = cipher()
    test_connection(email, password, imap_host, imap_port, smtp_host, smtp_port)
    account = MailAccount.objects.filter(user=user).first()
    legacy = {}
    if account and not account.imap_host:
        old = server_settings(account)
        legacy = {"legacy_imap_host": old["imap_host"], "legacy_imap_port": old["imap_port"]}
    MailAccount.objects.update_or_create(
        user=user, defaults={"email": email, "encrypted_password": encryption.encrypt(password.encode()),
                             "imap_host": imap_host, "imap_port": imap_port,
                             "smtp_host": smtp_host, "smtp_port": smtp_port, **legacy},
    )


def select_inbox(connection):
    status, _ = connection.select("INBOX", readonly=True)
    if status != "OK":
        raise MailError("Unable to open the inbox.")
    _, values = connection.response("UIDVALIDITY")
    if not values or not values[0] or not re.fullmatch(rb"[0-9]+", values[0]):
        raise MailError("The mail server did not return a valid inbox identifier.")
    return values[0].decode("ascii")


def fetch(connection, uid, parts):
    status, data = connection.uid("fetch", uid, parts)
    if status != "OK":
        raise MailError("Unable to retrieve the message from the mail server.")
    for item in data:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], bytes):
            return item[1]
    raise MailError("The message is no longer available.")


def message_data(raw, message_id, include_body=False):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    addresses = getaddresses(message.get_all("from", []))
    name, address = addresses[0] if addresses else ("", "")
    try:
        received = parsedate_to_datetime(message.get("date", ""))
        if received.tzinfo is None:
            received = received.replace(tzinfo=datetime_timezone.utc)
    except (TypeError, ValueError, OverflowError):
        received = timezone.now()
    body = ""
    if include_body:
        part = message.get_body(preferencelist=("plain", "html")) if message.is_multipart() else message
        if part and part.get_content_maintype() == "text":
            payload = part.get_payload(decode=True) or b""
            try:
                body = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            except LookupError:
                body = payload.decode("utf-8", errors="replace")
            if part.get_content_subtype() == "html":
                body = unescape(strip_tags(body))
    return {"id": message_id, "subject": str(message.get("subject", "")), "sender_name": name,
            "sender_address": address, "received_at": received, "body": body}


def message_prefix(account, config):
    if not account.imap_host or (
        account.legacy_imap_host
        and (config["imap_host"].lower(), config["imap_port"])
        == (account.legacy_imap_host.lower(), account.legacy_imap_port)
    ):
        return f"imap:{account.email.lower()}"
    return f"imap2:{config['imap_host'].lower()}:{config['imap_port']}:{account.email.lower()}"


def inbox(user):
    account, password = credentials(user)
    config = server_settings(account)
    with imap_connection(account.email, password, config["imap_host"], config["imap_port"]) as connection:
        validity = select_inbox(connection)
        status, data = connection.uid("search", None, "ALL")
        if status != "OK" or not data or data[0] is None:
            raise MailError("Unable to list inbox messages.")
        uids = data[0].split()[-30:]
        messages = []
        for uid in reversed(uids):
            if not re.fullmatch(rb"[0-9]+", uid):
                raise MailError("The mail server returned an invalid message identifier.")
            message_id = f"{message_prefix(account, config)}:{validity}:{uid.decode('ascii')}"
            raw = fetch(connection, uid.decode("ascii"), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            messages.append(message_data(raw, message_id))
        return messages


def get_message(user, message_id):
    account, password = credentials(user)
    config = server_settings(account)
    match = re.fullmatch(re.escape(message_prefix(account, config)) + r":([0-9]+):([0-9]+)", message_id)
    if not match:
        raise MailError("Invalid message identifier for this mailbox.")
    with imap_connection(account.email, password, config["imap_host"], config["imap_port"]) as connection:
        if select_inbox(connection) != match.group(1):
            raise MailError("The inbox has changed; refresh it and try again.")
        uid = match.group(2)
        status, data = connection.uid("fetch", uid, "(RFC822.SIZE)")
        size = re.search(rb"RFC822\.SIZE\s+([0-9]+)", b" ".join(item for item in data if isinstance(item, bytes))) if data else None
        if status != "OK" or not size:
            raise MailError("Unable to determine the message size.")
        if int(size.group(1)) > 10 * 1024 * 1024:
            raise MailError("This message exceeds the 10 MB viewing limit.")
        return message_data(fetch(connection, uid, "(BODY.PEEK[])"), message_id, include_body=True)


def send(user, recipient, subject, body):
    try:
        account, password = credentials(user)
    except MailError as exc:
        raise MailNotSentError(str(exc)) from exc
    config = server_settings(account)
    message = EmailMessage()
    message["From"] = account.email
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    with smtp_connection(account.email, password, config["smtp_host"], config["smtp_port"]) as connection:
        connection.send_message(message)
