"""Safe SMTP/IMAP email tools with contact lookup and confirmation gates."""

from __future__ import annotations

import asyncio
import email
import imaplib
import smtplib
from email.header import decode_header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from ultron.hub.tools.base import ToolContext, ToolRegistry, ToolSpec


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts)


async def send_email(recipient: str, subject: str, body: str, *, ctx: ToolContext) -> str:
    s = ctx.settings
    if not (s.smtp_server and s.email_address and s.email_password):
        return "Email sending is not configured. Set SMTP_SERVER, EMAIL_ADDRESS, and EMAIL_PASSWORD in .env."

    resolved_to = recipient.strip()
    if "@" not in resolved_to:
        contact = ctx.memory.get_contact(resolved_to)
        if contact and contact.get("email"):
            resolved_to = contact["email"]
        else:
            return f"Recipient '{recipient}' is not an email address and wasn't found in saved contacts."

    def _send() -> str:
        msg = MIMEMultipart()
        msg["From"] = s.email_address
        msg["To"] = resolved_to
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain", "utf-8"))

        with smtplib.SMTP(s.smtp_server, s.smtp_port, timeout=15) as server:
            server.starttls()
            server.login(s.email_address, s.email_password)
            server.send_message(msg)
        return f"Email sent to {resolved_to} with subject '{subject}'."

    return await asyncio.to_thread(_send)


async def check_inbox(limit: int = 5, unread_only: bool = True, *, ctx: ToolContext) -> str:
    s = ctx.settings
    if not (s.imap_server and s.email_address and s.email_password):
        return "Email inbox is not configured. Set IMAP_SERVER, EMAIL_ADDRESS, and EMAIL_PASSWORD in .env."

    def _fetch() -> str:
        mail = imaplib.IMAP4_SSL(s.imap_server, s.imap_port)
        try:
            mail.login(s.email_address, s.email_password)
            mail.select("INBOX", readonly=True)
            criteria = "(UNSEEN)" if unread_only else "ALL"
            status, data = mail.search(None, criteria)
            if status != "OK" or not data or not data[0]:
                return "No unread emails." if unread_only else "Inbox is empty."

            ids = data[0].split()[-max(1, min(limit, 10)) :]
            lines = [f"{'Unread' if unread_only else 'Recent'} emails ({len(ids)}):"]
            for idx, e_id in enumerate(reversed(ids), 1):
                st, msg_data = mail.fetch(e_id, "(RFC822)")
                if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                msg = email.message_from_bytes(msg_data[0][1])
                sender = _decode_mime_header(msg.get("From"))
                subj = _decode_mime_header(msg.get("Subject")) or "(no subject)"
                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        ctype = part.get_content_type()
                        disp = str(part.get("Content-Disposition") or "")
                        if ctype == "text/plain" and "attachment" not in disp.lower():
                            payload = part.get_payload(decode=True) or b""
                            charset = part.get_content_charset() or "utf-8"
                            body = payload.decode(charset, errors="replace")
                            break
                else:
                    payload = msg.get_payload(decode=True) or b""
                    charset = msg.get_content_charset() or "utf-8"
                    body = payload.decode(charset, errors="replace")
                snippet = " ".join(body.split())[:140]
                lines.append(f"{idx}. From: {sender} | Subject: {subj}\n   Preview: {snippet}")
            return "\n".join(lines)
        finally:
            try:
                mail.close()
            except Exception:
                pass
            try:
                mail.logout()
            except Exception:
                pass

    return await asyncio.to_thread(_fetch)


def register_email_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="send_email",
            description="Send an email (resolves saved contact aliases automatically). Requires confirmation.",
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {"type": "string", "description": "Email address or saved contact alias"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["recipient", "subject", "body"],
            },
            handler=send_email,
            requires_confirmation=True,
            category="email",
            offline_safe=False,
        )
    )
    registry.register(
        ToolSpec(
            name="check_inbox",
            description="Check recent or unread emails via IMAP.",
            parameters={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 5},
                    "unread_only": {"type": "boolean", "default": True},
                },
            },
            handler=check_inbox,
            category="email",
            offline_safe=False,
        )
    )
