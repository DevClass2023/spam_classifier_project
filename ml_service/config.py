import os
import logging
from datetime import datetime, timezone
from pathlib import Path

import joblib
from django.conf import settings
from sentence_transformers import SentenceTransformer

logger = logging.getLogger(__name__)

BASE_DIR = settings.BASE_DIR


class MlServiceConfig:
    classifier_model = None
    sentence_transformer = None
    model_name: str | None = None
    transformer_name: str | None = None
    loaded_at: str | None = None

    def load_models_on_startup(self) -> bool:
        # Primary location (where the notebook now saves directly)
        primary = os.path.join(BASE_DIR, 'ml_service', 'models')
        # Legacy fallback — old notebook saved here before the fix
        fallback = os.path.join(BASE_DIR, 'models')

        models_dir = primary
        if not os.path.exists(primary) or not any(
            f.startswith('best_model_') and f.endswith('.pkl')
            for f in (os.listdir(primary) if os.path.exists(primary) else [])
        ):
            if os.path.exists(fallback) and any(
                f.startswith('best_model_') and f.endswith('.pkl')
                for f in os.listdir(fallback)
            ):
                logger.warning(
                    f"No model in {primary}. Falling back to legacy location: {fallback}"
                )
                models_dir = fallback

        logger.info(f"Loading ML models from: {models_dir}")

        if not os.path.exists(models_dir):
            logger.critical(f"ML models directory not found: {models_dir}")
            return False

        try:
            model_files = [
                f for f in os.listdir(models_dir)
                if f.startswith('best_model_') and f.endswith('.pkl')
            ]
            if not model_files:
                logger.critical(f"No 'best_model_*.pkl' files in {models_dir}")
                return False

            latest = max(
                model_files,
                key=lambda f: os.path.getmtime(os.path.join(models_dir, f))
            )
            model_filepath = os.path.join(models_dir, latest)
            logger.info(f"Loading model: {model_filepath}")

            with open(model_filepath, 'rb') as f:
                saved_data = joblib.load(f)

            if not (isinstance(saved_data, dict) and 'model' in saved_data and 'transformer' in saved_data):
                logger.critical(
                    "Pickled data must be a dict with 'model' and 'transformer' keys."
                )
                return False

            self.classifier_model = saved_data['model']
            transformer_name = saved_data['transformer']
            os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')
            try:
                self.sentence_transformer = SentenceTransformer(transformer_name, local_files_only=True)
            except Exception:
                os.environ.pop('TRANSFORMERS_OFFLINE', None)
                self.sentence_transformer = SentenceTransformer(transformer_name)

            self.model_name = latest
            self.transformer_name = transformer_name
            self.loaded_at = datetime.now(timezone.utc).isoformat()

            logger.info(
                f"Models loaded successfully. "
                f"Classifier: {type(self.classifier_model).__name__}, "
                f"Transformer: {transformer_name}"
            )
            return True

        except Exception as e:
            logger.critical(f"Failed to load ML models: {e}", exc_info=True)
            self.classifier_model = None
            self.sentence_transformer = None
            self.model_name = None
            self.loaded_at = None
            return False

    def get_classifier(self):
        return self.classifier_model

    def get_transformer(self):
        return self.sentence_transformer


ml_config = MlServiceConfig()
