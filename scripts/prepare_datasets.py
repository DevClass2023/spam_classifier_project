"""
Dataset Preparation Script
==========================
Downloads and converts public email spam datasets into a standardised
two-column CSV format (label, text) ready for retrain_model.py.

Usage
-----
  # Download and prepare both datasets:
  python scripts/prepare_datasets.py --all --output-dir data/

  # Individual datasets:
  python scripts/prepare_datasets.py --spamassassin --output-dir data/
  python scripts/prepare_datasets.py --enron       --output-dir data/

  # Then retrain:
  python scripts/retrain_model.py \\
      --extra-datasets data/spamassassin.csv data/enron_email.csv \\
      --corrections corrections.csv

Notes
-----
SpamAssassin Public Corpus (~6,000 emails) — Apache 2.0 license.
  Source: https://spamassassin.apache.org/old/publiccorpus/

Enron Email Corpus (~33,700 spam/ham emails) — public domain.
  Source: https://www2.aueb.gr/users/ion/data/enron-spam/

Both corpora contain real multi-paragraph emails and are the gold-standard
for email (not SMS) spam classification benchmarks.
"""
import argparse
import csv
import email
import os
import re
import ssl
import tarfile
import urllib.request
from pathlib import Path

import pandas as pd

_SSL_CONTEXT = ssl._create_unverified_context()


def _urlretrieve(url: str, dest: Path) -> None:
    """Download url to dest. SSL verification disabled for academic corpus hosts."""
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_SSL_CONTEXT))
    with opener.open(url) as resp, open(dest, 'wb') as f:
        f.write(resp.read())


# ---------------------------------------------------------------------------
# SpamAssassin
# ---------------------------------------------------------------------------

SPAMASSASSIN_TARBALLS = [
    # Ham
    ("https://spamassassin.apache.org/old/publiccorpus/20021010_easy_ham.tar.bz2",   "ham"),
    ("https://spamassassin.apache.org/old/publiccorpus/20021010_hard_ham.tar.bz2",   "ham"),
    ("https://spamassassin.apache.org/old/publiccorpus/20030228_easy_ham.tar.bz2",   "ham"),
    ("https://spamassassin.apache.org/old/publiccorpus/20030228_easy_ham_2.tar.bz2", "ham"),
    # Spam
    ("https://spamassassin.apache.org/old/publiccorpus/20021010_spam.tar.bz2",       "spam"),
    ("https://spamassassin.apache.org/old/publiccorpus/20030228_spam.tar.bz2",       "spam"),
    ("https://spamassassin.apache.org/old/publiccorpus/20030228_spam_2.tar.bz2",     "spam"),
]


def _extract_email_text(raw: bytes) -> str:
    """Parse a raw RFC-2822 email and return readable subject + body text."""
    try:
        msg = email.message_from_bytes(raw)
    except Exception:
        return raw.decode('utf-8', errors='ignore')

    subject = msg.get('Subject', '')
    body_parts = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == 'text/plain':
                payload = part.get_payload(decode=True)
                if payload:
                    body_parts.append(payload.decode('utf-8', errors='ignore'))
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            body_parts.append(payload.decode('utf-8', errors='ignore'))

    body = '\n'.join(body_parts).strip()
    return f"Subject: {subject}\n\n{body}" if subject else body


def prepare_spamassassin(output_dir: Path) -> Path:
    cache_dir = output_dir / '_sa_cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / 'spamassassin.csv'

    rows = []
    for url, label in SPAMASSASSIN_TARBALLS:
        tarball_name = url.split('/')[-1]
        tarball_path = cache_dir / tarball_name

        if not tarball_path.exists():
            print(f"  Downloading {tarball_name} …")
            _urlretrieve(url, tarball_path)
        else:
            print(f"  Using cached {tarball_name}")

        print(f"  Extracting ({label}) …")
        with tarfile.open(tarball_path, 'r:bz2') as tf:
            for member in tf.getmembers():
                if member.isfile() and not member.name.endswith('cmds'):
                    f = tf.extractfile(member)
                    if f:
                        raw   = f.read()
                        text  = _extract_email_text(raw)
                        text  = re.sub(r'\s+', ' ', text).strip()
                        if len(text) > 20:
                            rows.append({'label': label, 'text': text})

    print(f"  SpamAssassin: {len(rows)} emails extracted. Writing CSV …")
    _write_csv(rows, output_path)
    return output_path


# ---------------------------------------------------------------------------
# Enron  — tries multiple sources in order until one works
# ---------------------------------------------------------------------------

ENRON_CSV_URLS = [
    # GitHub (main branch)
    "https://raw.githubusercontent.com/MWiechmann/enron_spam_data/main/enron_spam_data.csv",
    # GitHub (master branch — older repos)
    "https://raw.githubusercontent.com/MWiechmann/enron_spam_data/master/enron_spam_data.csv",
]


def _download_enron_csv(raw_csv: Path) -> None:
    """Try each URL in order; fall back to HuggingFace datasets library."""
    for url in ENRON_CSV_URLS:
        try:
            print(f"  Trying {url.split('/')[2]} ({url.split('/')[-2]} branch) ...")
            _urlretrieve(url, raw_csv)
            print("  Download OK.")
            return
        except Exception as e:
            print(f"  Failed: {e}")

    # HuggingFace fallback — uses the `datasets` library
    print("  Falling back to HuggingFace datasets library ...")
    try:
        from datasets import load_dataset
    except ImportError:
        import subprocess, sys
        subprocess.check_call([sys.executable, '-m', 'pip', 'install', 'datasets', '-q'])
        from datasets import load_dataset

    ds = load_dataset("SetFit/enron_spam", split="train+test", trust_remote_code=True)
    # Columns: text, label, label_text, subject, message_id
    rows = []
    for item in ds:
        label_text = item.get('label_text', '').strip().lower()
        if label_text not in ('spam', 'ham'):
            label_text = 'spam' if item.get('label', 0) == 1 else 'ham'
        subject = item.get('subject', '') or ''
        text    = item.get('text', '') or ''
        combined = f"Subject: {subject}\n\n{text}".strip() if subject else text.strip()
        if len(combined) > 20:
            rows.append({'label': label_text, 'text': combined})

    tmp_df = pd.DataFrame(rows)
    tmp_df.to_csv(raw_csv, index=False, encoding='utf-8')
    print(f"  HuggingFace download OK — {len(rows)} emails.")


def prepare_enron(output_dir: Path) -> Path:
    cache_dir   = output_dir / '_enron_cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    raw_csv     = cache_dir / 'enron_spam_data.csv'
    output_path = output_dir / 'enron_email.csv'

    if not raw_csv.exists():
        _download_enron_csv(raw_csv)
    else:
        print("  Using cached enron_spam_data.csv")

    print("  Converting ...")
    df = pd.read_csv(raw_csv, encoding='utf-8', on_bad_lines='skip')

    # Normalise column names — GitHub CSV uses "Spam/Ham" and "Message"
    if 'Spam/Ham' in df.columns:
        df = df.rename(columns={'Spam/Ham': 'label', 'Message': 'text'})
        if 'Subject' in df.columns:
            df['text'] = ('Subject: ' + df['Subject'].fillna('').astype(str)
                          + '\n\n' + df['text'].fillna('').astype(str))

    df['label'] = df['label'].str.strip().str.lower()
    df['text']  = df['text'].fillna('').astype(str).str.strip()

    df = df[df['label'].isin({'spam', 'ham'})][['label', 'text']]
    df = df[df['text'].str.len() > 20].drop_duplicates(subset='text')

    rows = df.to_dict('records')
    print(f"  Enron: {len(rows)} emails. Writing CSV ...")
    _write_csv(rows, output_path)
    return output_path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_csv(rows: list[dict], path: Path) -> None:
    with open(path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['label', 'text'])
        writer.writeheader()
        writer.writerows(rows)

    ham_count  = sum(1 for r in rows if r['label'] == 'ham')
    spam_count = sum(1 for r in rows if r['label'] == 'spam')
    print(f"  Saved {path}  (ham={ham_count}, spam={spam_count}, total={len(rows)})")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Download and prepare email spam datasets")
    parser.add_argument('--output-dir', default='data', help='Output directory (default: data/)')
    parser.add_argument('--spamassassin', action='store_true', help='Prepare SpamAssassin corpus')
    parser.add_argument('--enron',        action='store_true', help='Prepare Enron corpus')
    parser.add_argument('--all',          action='store_true', help='Prepare all datasets')
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if not (args.all or args.spamassassin or args.enron):
        parser.print_help()
        return

    prepared = []

    if args.all or args.spamassassin:
        print("\n[SpamAssassin Public Corpus]")
        path = prepare_spamassassin(output_dir)
        prepared.append(str(path))

    if args.all or args.enron:
        print("\n[Enron Email Corpus]")
        path = prepare_enron(output_dir)
        prepared.append(str(path))

    if prepared:
        print("\n" + "=" * 60)
        print("DONE. Now retrain with the new datasets:")
        print()
        datasets_arg = ' '.join(prepared)
        print(f"  python scripts/retrain_model.py \\")
        print(f"      --extra-datasets {datasets_arg} \\")
        print(f"      --n-trials 50")
        print("=" * 60)


if __name__ == '__main__':
    main()
