"""
Standalone Active Learning Retraining Script
=============================================
Run this OUTSIDE Django after exporting corrections with:
    python manage.py retrain_from_feedback --output corrections.csv

Then retrain:
    # Minimal (existing spam.csv only):
    python scripts/retrain_model.py

    # With corrections:
    python scripts/retrain_model.py --corrections corrections.csv

    # With Enron + SpamAssassin email datasets (recommended):
    python scripts/retrain_model.py \\
        --extra-datasets data/enron_email.csv data/spamassassin.csv \\
        --corrections corrections.csv

This script:
  1. Loads base + any extra datasets, merges, deduplicates
  2. Applies user corrections (corrections override original labels)
  3. Re-encodes with SentenceTransformer
  4. Retrains the best classifier using Optuna hyperparameter tuning
  5. Applies probability calibration (CalibratedClassifierCV)
  6. Saves the new best_model_<timestamp>.pkl to ml_service/models/
  7. Prints a before/after accuracy comparison

Requirements: Run from the project root with the venv active.
"""
import argparse
import logging
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.metrics import classification_report, confusion_matrix, f1_score
from sklearn.model_selection import StratifiedKFold, cross_val_score, train_test_split
from sklearn.svm import SVC

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR   = PROJECT_ROOT / 'ml_service' / 'models'
SPAM_CSV     = PROJECT_ROOT / 'spam.csv'


# ---------------------------------------------------------------------------
# Dataset loading
# ---------------------------------------------------------------------------

def _load_single_csv(path: Path) -> pd.DataFrame:
    """
    Load a CSV that has at minimum a 'label' column ('spam'/'ham') and a 'text'
    column. Also understands the original UCI SMS format (v1/v2 columns).
    """
    logger.info(f"  Loading {path} ...")
    df = pd.read_csv(path, encoding='latin-1')

    # Normalise UCI SMS Spam Collection format (v1, v2)
    if 'v1' in df.columns and 'v2' in df.columns:
        df = df[['v1', 'v2']].copy()
        df.columns = ['label', 'text']

    required = {'label', 'text'}
    missing  = required - set(df.columns)
    if missing:
        raise ValueError(
            f"{path.name}: missing columns {missing}. "
            f"CSV must have 'label' (spam/ham) and 'text' columns."
        )

    df['label'] = df['label'].str.strip().str.lower()
    df['text']  = df['text'].astype(str).str.strip()
    df = df.dropna(subset=['label', 'text'])
    df = df[df['label'].isin({'spam', 'ham'})]

    label_dist = df['label'].value_counts().to_dict()
    logger.info(f"    {len(df)} rows — {label_dist}")
    return df[['label', 'text']]


def load_dataset(extra_csvs: list[str] | None, corrections_csv: str | None) -> pd.DataFrame:
    frames = [_load_single_csv(SPAM_CSV)]

    for csv_path in (extra_csvs or []):
        try:
            frames.append(_load_single_csv(Path(csv_path)))
        except Exception as exc:
            logger.warning(f"Skipping {csv_path}: {exc}")

    df = pd.concat(frames, ignore_index=True)
    logger.info(f"Combined before dedup: {len(df)} rows")
    df = df.drop_duplicates(subset='text')
    logger.info(f"After dedup: {len(df)} rows — {df['label'].value_counts().to_dict()}")

    if corrections_csv:
        logger.info(f"Applying corrections from {corrections_csv}")
        corrections = pd.read_csv(corrections_csv)[['text', 'label']].copy()
        corrections['label'] = corrections['label'].str.strip().str.lower()
        corrections['text']  = corrections['text'].astype(str).str.strip()
        corrections = corrections[corrections['label'].isin({'spam', 'ham'})]

        df = df[~df['text'].isin(corrections['text'])]
        df = pd.concat([df, corrections], ignore_index=True)
        logger.info(
            f"After corrections: {len(df)} rows "
            f"({len(corrections)} corrections applied) — "
            f"{df['label'].value_counts().to_dict()}"
        )

    return df


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------

def encode_texts(texts: list[str], transformer_name: str):
    import os
    from sentence_transformers import SentenceTransformer
    logger.info(f"Encoding {len(texts)} texts with '{transformer_name}'…")
    # Use cached model — avoid network calls that fail on DNS errors
    os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')
    os.environ.setdefault('HF_DATASETS_OFFLINE', '1')
    try:
        model = SentenceTransformer(transformer_name, local_files_only=True)
    except Exception:
        # If local cache not found fall back to online download
        os.environ.pop('TRANSFORMERS_OFFLINE', None)
        model = SentenceTransformer(transformer_name)
    embeddings = model.encode(texts, batch_size=64, show_progress_bar=True)
    logger.info(f"Embeddings shape: {embeddings.shape}")
    return embeddings, model


# ---------------------------------------------------------------------------
# Training
# ---------------------------------------------------------------------------

def tune_and_train(X_train: np.ndarray, y_train: list, n_trials: int = 30):
    import optuna
    optuna.logging.set_verbosity(optuna.logging.WARNING)

    def objective(trial):
        C      = trial.suggest_float('C', 1e-2, 100, log=True)
        kernel = trial.suggest_categorical('kernel', ['rbf', 'linear'])
        gamma  = trial.suggest_categorical('gamma', ['scale', 'auto'])
        clf    = SVC(C=C, kernel=kernel, gamma=gamma, probability=True, random_state=42)
        cv     = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
        return cross_val_score(clf, X_train, y_train, cv=cv, scoring='f1_weighted', n_jobs=-1).mean()

    study = optuna.create_study(direction='maximize')
    study.optimize(objective, n_trials=n_trials, show_progress_bar=True)
    logger.info(f"Best Optuna params: {study.best_params}")

    best_clf   = SVC(**study.best_params, probability=True, random_state=42)
    calibrated = CalibratedClassifierCV(best_clf, method='sigmoid', cv=5)
    calibrated.fit(X_train, y_train)
    return calibrated


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate(model, X_test: np.ndarray, y_test: list) -> float:
    y_pred = model.predict(X_test)
    print("\n" + "=" * 60)
    print("  EVALUATION REPORT")
    print("=" * 60)
    print(classification_report(y_test, y_pred, target_names=['ham', 'spam']))
    print("Confusion Matrix:")
    print(confusion_matrix(y_test, y_pred))
    return f1_score(y_test, y_pred, average='weighted')


# ---------------------------------------------------------------------------
# Model persistence
# ---------------------------------------------------------------------------

def save_model(model, transformer_name: str) -> str:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    ts       = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    filename = f"best_model_{ts}.pkl"
    filepath = MODELS_DIR / filename
    joblib.dump({'model': model, 'transformer': transformer_name}, filepath)
    logger.info(f"Model saved → {filepath}")
    return str(filepath)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Retrain spam classifier with optional extra datasets")
    parser.add_argument(
        '--extra-datasets', nargs='*', default=[],
        metavar='CSV',
        help=(
            'Additional CSV files to merge (must have label and text columns). '
            'Example: data/enron_email.csv data/spamassassin.csv'
        ),
    )
    parser.add_argument('--corrections', type=str, default=None, help='Path to corrections CSV')
    parser.add_argument(
        '--transformer',
        type=str,
        default='paraphrase-multilingual-MiniLM-L12-v2',
        help=(
            'SentenceTransformer model. '
            'Default: paraphrase-multilingual-MiniLM-L12-v2 (50+ languages). '
            'English-only alternative: all-MiniLM-L6-v2 (faster, smaller).'
        ),
    )
    parser.add_argument('--n-trials',   type=int,   default=30,  help='Optuna trials')
    parser.add_argument('--test-size',  type=float, default=0.2, help='Test split fraction')
    args = parser.parse_args()

    df = load_dataset(args.extra_datasets, args.corrections)

    X = df['text'].tolist()
    y = df['label'].tolist()

    embeddings, _ = encode_texts(X, args.transformer)

    X_train, X_test, y_train, y_test = train_test_split(
        embeddings, y,
        test_size=args.test_size,
        random_state=42,
        stratify=y,
    )
    logger.info(f"Train: {len(X_train)}, Test: {len(X_test)}")

    logger.info(f"Tuning with {args.n_trials} Optuna trials…")
    best_model = tune_and_train(X_train, y_train, n_trials=args.n_trials)

    f1 = evaluate(best_model, X_test, y_test)
    logger.info(f"Weighted F1 on test set: {f1:.4f}")

    path = save_model(best_model, args.transformer)
    print(f"\n  Model saved: {path}")
    print("  Restart Django to load the new model automatically.")


if __name__ == '__main__':
    main()
