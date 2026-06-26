import email
import email.header
import html
import imaplib
import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

PROVIDER_HOSTS = {
    'gmail':   ('imap.gmail.com', 993),
    'outlook': ('outlook.office365.com', 993),
    'yahoo':   ('imap.mail.yahoo.com', 993),
}


def _decode_header(value):
    if not value:
        return ''
    parts = email.header.decode_header(value)
    result = []
    for part, charset in parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or 'utf-8', errors='replace'))
        else:
            result.append(str(part))
    return ' '.join(result)


def _extract_body(msg):
    body = ''
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp  = str(part.get('Content-Disposition', ''))
            if 'attachment' in disp:
                continue
            if ctype == 'text/plain':
                charset = part.get_content_charset() or 'utf-8'
                try:
                    body += part.get_payload(decode=True).decode(charset, errors='replace')
                except Exception:
                    pass
            elif ctype == 'text/html' and not body:
                charset = part.get_content_charset() or 'utf-8'
                try:
                    raw = part.get_payload(decode=True).decode(charset, errors='replace')
                    clean = re.sub(r'<[^>]+>', ' ', raw)
                    body += html.unescape(re.sub(r'\s+', ' ', clean).strip())
                except Exception:
                    pass
    else:
        charset = msg.get_content_charset() or 'utf-8'
        try:
            body = msg.get_payload(decode=True).decode(charset, errors='replace')
        except Exception:
            body = str(msg.get_payload())
    return body.strip()


def scan_imap_account(imap_account, ml_config, user):
    """
    Connect to IMAP, classify unread (or all) emails.
    Returns (results_list, error_str).
    """
    from .models import EmailClassification

    if imap_account.provider != 'custom':
        host, port = PROVIDER_HOSTS.get(imap_account.provider, ('', 993))
    else:
        host, port = imap_account.imap_host, imap_account.imap_port

    if not host:
        return [], 'No IMAP host configured.'

    classifier  = ml_config.get_classifier()
    transformer = ml_config.get_transformer()
    if not classifier or not transformer:
        return [], 'ML model not loaded — restart the server.'

    results = []
    try:
        mail = imaplib.IMAP4_SSL(host, port)
        mail.login(imap_account.username, imap_account.password)

        status, _ = mail.select(imap_account.folder)
        if status != 'OK':
            mail.logout()
            return [], f"Cannot open folder '{imap_account.folder}'."

        criteria = 'UNSEEN' if imap_account.scan_unread_only else 'ALL'
        status, data = mail.search(None, criteria)
        if status != 'OK':
            mail.logout()
            return [], 'Mailbox search failed.'

        ids = data[0].split()[-50:]  # at most 50 per scan

        for msg_id in ids:
            try:
                status, msg_data = mail.fetch(msg_id, '(RFC822)')
                if status != 'OK':
                    continue
                raw   = msg_data[0][1]
                msg   = email.message_from_bytes(raw)
                mid   = msg.get('Message-ID', '').strip()

                if mid and EmailClassification.objects.filter(
                    user=user, imap_message_id=mid
                ).exists():
                    continue

                subject  = _decode_header(msg.get('Subject', ''))
                from_hdr = _decode_header(msg.get('From', ''))
                body     = _extract_body(msg)
                text     = f"From: {from_hdr}\nSubject: {subject}\n\n{body}"[:50000]

                if not text.strip():
                    continue

                emb   = transformer.encode([text], convert_to_tensor=False)
                pred  = str(classifier.predict(emb)[0])
                proba = classifier.predict_proba(emb)[0]
                classes = list(classifier.classes_)
                try:
                    conf = float(proba[classes.index(pred)])
                except (ValueError, IndexError):
                    conf = float(max(proba))

                obj = EmailClassification.objects.create(
                    user=user,
                    email_text=text,
                    classified_as=pred,
                    prediction_confidence=round(conf, 4),
                    rule_applied=False,
                    source='imap',
                    imap_message_id=mid[:500] if mid else None,
                )
                results.append({
                    'subject':    (subject[:80] or '(no subject)'),
                    'from_addr':  from_hdr[:60],
                    'prediction': pred,
                    'confidence': round(conf * 100, 1),
                    'id':         obj.id,
                })
            except Exception as exc:
                logger.warning(f'IMAP: skipped message {msg_id}: {exc}')
                continue

        mail.logout()
        imap_account.last_scanned_at       = datetime.now(timezone.utc)
        imap_account.emails_scanned_total += len(results)
        imap_account.save(update_fields=['last_scanned_at', 'emails_scanned_total'])
        logger.info(f'IMAP scan {user.username}: {len(results)} new emails')
        return results, ''

    except imaplib.IMAP4.error as exc:
        msg = str(exc)
        if 'AUTHENTICATIONFAILED' in msg or 'Invalid credentials' in msg or 'authentication failed' in msg.lower():
            return [], 'Authentication failed — check your email and App Password.'
        return [], f'IMAP error: {msg}'
    except Exception as exc:
        logger.exception(f'IMAP scan failed for {user.username}: {exc}')
        return [], f'Connection error: {exc}'
