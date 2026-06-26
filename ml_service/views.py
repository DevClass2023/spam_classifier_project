import io
import logging
import re
import unicodedata

from django.db import connection
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from .config import ml_config
from core.models import EmailClassification, UserFilterRule

logger = logging.getLogger(__name__)

# Confidence below this is flagged as "uncertain" — new/evasive attack pattern
UNCERTAINTY_THRESHOLD = 0.65


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def normalize_email_text(text: str) -> str:
    """
    Reduce common adversarial obfuscation tricks before embedding.
    - Normalises unicode lookalikes  (€→e, ₣→F, ø→o)
    - Collapses spaced-out words     (f r e e → free)
    - Strips zero-width / invisible chars
    """
    # Unicode normalisation: decompose then ASCII-encode (drops diacritics & lookalikes)
    text = unicodedata.normalize('NFKD', text)
    text = text.encode('ascii', 'ignore').decode('ascii')
    # Remove zero-width and invisible Unicode control characters
    text = re.sub(r'[​-‏‪-‮⁠-⁯﻿]', '', text)
    # Collapse excessive whitespace (catches 'f r e e  m o n e y')
    text = re.sub(r'\s+', ' ', text).strip()
    return text


def apply_header_signals(
    prediction: str,
    confidence: float,
    spf_pass: bool | None,
    dkim_pass: bool | None,
) -> tuple[str, float]:
    """
    Adjust ML confidence using SPF/DKIM email authentication results.

    Real-world spam filters (SpamAssassin, Gmail) combine ML scores with
    header authentication signals.  This mirrors that approach:

    - Both fail → likely spoofed sender; escalate borderline ham to spam.
    - Both pass  → authenticated sender; de-escalate borderline spam to ham.
    """
    if spf_pass is None and dkim_pass is None:
        return prediction, confidence

    both_fail = (spf_pass is False) and (dkim_pass is False)
    both_pass = (spf_pass is True) and (dkim_pass is True)

    if both_fail and prediction == 'ham' and confidence < 0.80:
        logger.info("Header signals: SPF+DKIM both FAIL — escalating ham→spam")
        return 'spam', 0.73

    if both_pass and prediction == 'spam' and confidence < 0.65:
        adjusted = round(1.0 - confidence * 0.6, 4)
        logger.info(f"Header signals: SPF+DKIM both PASS — de-escalating spam→ham ({adjusted:.2f})")
        return 'ham', adjusted

    return prediction, confidence


# ---------------------------------------------------------------------------
# OCR: extract text from image / PDF attachments
# ---------------------------------------------------------------------------

def extract_text_from_file(file_obj) -> tuple[str, str]:
    """
    Extract plain text from an uploaded image or PDF.
    Returns (extracted_text, error_message).
    error_message is empty string on success.
    """
    filename = getattr(file_obj, 'name', '').lower()

    if filename.endswith('.pdf'):
        return _extract_pdf_text(file_obj)
    elif filename.endswith(('.png', '.jpg', '.jpeg', '.tiff', '.bmp', '.gif', '.webp')):
        return _extract_image_text(file_obj)
    else:
        return '', f"Unsupported file type: {filename.split('.')[-1]}"


def _extract_pdf_text(file_obj) -> tuple[str, str]:
    try:
        from pdfminer.high_level import extract_text as pdf_extract
        text = pdf_extract(file_obj)
        text = re.sub(r'\s+', ' ', text or '').strip()
        logger.info(f"PDF OCR extracted {len(text)} chars")
        return text, ''
    except ImportError:
        return '', 'pdfminer.six not installed. Run: pip install pdfminer.six'
    except Exception as exc:
        logger.warning(f"PDF extraction failed: {exc}")
        return '', f'PDF extraction failed: {exc}'


def _extract_image_text(file_obj) -> tuple[str, str]:
    try:
        import pytesseract
        from PIL import Image
        img = Image.open(io.BytesIO(file_obj.read()))
        text = pytesseract.image_to_string(img, timeout=30)
        text = re.sub(r'\s+', ' ', text or '').strip()
        logger.info(f"Image OCR extracted {len(text)} chars")
        return text, ''
    except ImportError:
        return '', 'pytesseract or Pillow not installed. Run: pip install pytesseract Pillow'
    except Exception as exc:
        logger.warning(f"Image OCR failed: {exc}")
        return '', f'Image OCR failed: {exc}'


# ---------------------------------------------------------------------------
# Language detection
# ---------------------------------------------------------------------------

def detect_language(text: str) -> str:
    """Return ISO 639-1 language code (e.g. 'en', 'fr', 'ar') or 'unknown'."""
    if len(text.strip()) < 20:
        return 'unknown'
    try:
        from langdetect import detect, LangDetectException
        return detect(text)
    except Exception:
        return 'unknown'


class PredictThrottle(UserRateThrottle):
    rate = '30/minute'
    scope = 'predict'


# ---------------------------------------------------------------------------
# Predict
# ---------------------------------------------------------------------------

class PredictSpamAPIView(APIView):
    """
    Classify an email as **spam** or **ham**.

    Accepts JSON **or** multipart/form-data (for file attachment OCR).

    Evaluation order:
    1. OCR extraction if an attachment file is uploaded
    2. Active per-user filter rules (whitelist wins over blacklist)
    3. ML model (SentenceTransformer + calibrated classifier)
    4. Email header signals (SPF / DKIM) adjust the final confidence
    5. Uncertainty flag when confidence < 0.65 (possible new attack pattern)
    """
    permission_classes = [IsAuthenticated]
    throttle_classes   = [PredictThrottle]
    parser_classes     = [JSONParser, MultiPartParser, FormParser]

    @extend_schema(
        summary="Classify an email as spam or ham",
        request={
            'application/json': {
                'type': 'object',
                'required': ['email_text'],
                'properties': {
                    'email_text':    {'type': 'string', 'description': 'Full email body text'},
                    'sender_email':  {'type': 'string', 'description': 'Sender email address (optional)'},
                    'spf_pass':      {'type': 'boolean', 'description': 'SPF authentication result (optional)'},
                    'dkim_pass':     {'type': 'boolean', 'description': 'DKIM authentication result (optional)'},
                },
            }
        },
        responses={
            200: {
                'type': 'object',
                'properties': {
                    'prediction':        {'type': 'string', 'enum': ['spam', 'ham']},
                    'confidence':        {'type': 'number'},
                    'email_text':        {'type': 'string'},
                    'classification_id': {'type': 'integer'},
                    'rule_applied':      {'type': 'boolean'},
                    'header_adjusted':   {'type': 'boolean'},
                },
            },
            400: {'description': 'Bad request — missing or invalid email_text'},
            503: {'description': 'ML models not yet loaded'},
        },
        examples=[
            OpenApiExample(
                'Basic classify',
                value={'email_text': 'Congratulations! You have won a free iPhone. Click here now!'},
            ),
            OpenApiExample(
                'With header signals',
                value={
                    'email_text': 'Your invoice is attached.',
                    'sender_email': 'billing@mycompany.com',
                    'spf_pass': True,
                    'dkim_pass': True,
                },
            ),
        ],
    )
    def post(self, request, *args, **kwargs):
        logger.info(f"Predict: request from {request.user.username}")

        email_text = request.data.get('email_text', '').strip()
        ocr_extracted = False
        ocr_error     = ''

        # ------------------------------------------------------------------
        # 0. OCR extraction from uploaded attachment (image / PDF)
        # ------------------------------------------------------------------
        attachment = request.FILES.get('attachment')
        if attachment:
            extracted, ocr_error = extract_text_from_file(attachment)
            if extracted:
                email_text    = (email_text + '\n\n' + extracted).strip() if email_text else extracted
                ocr_extracted = True
                logger.info(f"Predict: OCR extracted {len(extracted)} chars from {attachment.name}")
            elif ocr_error:
                logger.warning(f"Predict: OCR error — {ocr_error}")

        if not email_text:
            return Response(
                {"error": "email_text is required and cannot be empty."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(email_text) > 50000:
            return Response(
                {"error": "email_text exceeds 50,000 character limit."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sender_email  = request.data.get('sender_email', '').strip().lower()
        sender_domain = sender_email.split('@')[-1] if '@' in sender_email else ''
        spf_pass  = request.data.get('spf_pass')
        dkim_pass = request.data.get('dkim_pass')

        # Detect language for logging and response metadata
        detected_lang = detect_language(email_text)
        if detected_lang not in ('en', 'unknown'):
            logger.info(f"Predict: non-English email detected — lang={detected_lang}")

        # Normalise text to reduce adversarial obfuscation
        normalised_text = normalize_email_text(email_text)

        # ------------------------------------------------------------------
        # 1. Per-user filter rules (whitelist wins over blacklist)
        # ------------------------------------------------------------------
        rule_result = self._apply_filter_rules(
            request.user, normalised_text, sender_email, sender_domain
        )
        if rule_result is not None:
            prediction_label, matched_rule = rule_result
            instance = EmailClassification.objects.create(
                user=request.user,
                email_text=email_text,
                classified_as=prediction_label,
                prediction_confidence=1.0,
                rule_applied=True,
            )
            logger.info(
                f"Predict: rule {matched_rule['rule_type']}:{matched_rule['value']} "
                f"→ {prediction_label} for {request.user.username}"
            )
            return Response({
                "prediction":        prediction_label,
                "confidence":        1.0,
                "email_text":        email_text,
                "classification_id": instance.id,
                "rule_applied":      True,
                "header_adjusted":   False,
                "uncertain":         False,
                "detected_language": detected_lang,
                "ocr_extracted":     ocr_extracted,
                "ocr_error":         ocr_error if ocr_error else None,
                "rule_type":         matched_rule['rule_type'],
                "matched_value":     matched_rule['value'],
            }, status=status.HTTP_200_OK)

        # ------------------------------------------------------------------
        # 2. ML model
        # ------------------------------------------------------------------
        classifier  = ml_config.get_classifier()
        transformer = ml_config.get_transformer()

        if not classifier or not transformer:
            logger.critical("ML models not loaded — startup failure")
            return Response(
                {"error": "ML models are not ready. Please try again later."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            embedding = transformer.encode([normalised_text], convert_to_tensor=False)

            if not hasattr(classifier, 'predict_proba'):
                return Response(
                    {"error": "Classifier not configured for probability prediction."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

            prediction_label = str(classifier.predict(embedding)[0])
            pred_proba       = classifier.predict_proba(embedding)[0]
            classes          = list(classifier.classes_)

            try:
                spam_idx       = classes.index('spam')
                ham_idx        = classes.index('ham')
                raw_confidence = float(
                    pred_proba[spam_idx] if prediction_label == 'spam' else pred_proba[ham_idx]
                )
            except ValueError:
                raw_confidence = float(pred_proba[1] if prediction_label == 'spam' else pred_proba[0])

            # ------------------------------------------------------------------
            # 3. Email header signal adjustment
            # ------------------------------------------------------------------
            adjusted_label, adjusted_confidence = apply_header_signals(
                prediction_label, raw_confidence, spf_pass, dkim_pass
            )
            header_adjusted = (adjusted_label != prediction_label)

            # Uncertainty flag: low confidence may indicate new/unseen attack pattern
            is_uncertain = adjusted_confidence < UNCERTAINTY_THRESHOLD

            instance = EmailClassification.objects.create(
                user=request.user,
                email_text=email_text,
                classified_as=adjusted_label,
                prediction_confidence=round(adjusted_confidence, 4),
                rule_applied=False,
            )
            logger.info(
                f"Predict: {request.user.username} → {adjusted_label} "
                f"(conf {adjusted_confidence:.4f}, uncertain={is_uncertain}, "
                f"lang={detected_lang}, header_adj={header_adjusted}, ocr={ocr_extracted}). "
                f"ID: {instance.id}"
            )

            return Response({
                "prediction":        adjusted_label,
                "confidence":        round(adjusted_confidence, 4),
                "email_text":        email_text,
                "classification_id": instance.id,
                "rule_applied":      False,
                "header_adjusted":   header_adjusted,
                "uncertain":         is_uncertain,
                "detected_language": detected_lang,
                "ocr_extracted":     ocr_extracted,
                "ocr_error":         ocr_error if ocr_error else None,
            }, status=status.HTTP_200_OK)

        except Exception as exc:
            logger.exception(f"Predict: unhandled error for {request.user.username}: {exc}")
            return Response(
                {"error": "Internal server error during prediction."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @staticmethod
    def _apply_filter_rules(user, email_text: str, sender_email: str, sender_domain: str):
        email_lower = email_text.lower()
        rules = list(
            UserFilterRule.objects.filter(user=user, is_active=True)
            .values('rule_type', 'rule_category', 'value')
        )
        for rule_type in ('whitelist', 'blacklist'):
            for rule in rules:
                if rule['rule_type'] != rule_type:
                    continue
                value = rule['value'].lower()
                cat   = rule['rule_category']
                matched = (
                    (cat == 'keyword' and value in email_lower) or
                    (cat == 'sender'  and sender_email  and value == sender_email) or
                    (cat == 'domain'  and sender_domain and value == sender_domain)
                )
                if matched:
                    return ('ham' if rule_type == 'whitelist' else 'spam'), rule
        return None


# ---------------------------------------------------------------------------
# Extract Text (OCR)  — lets the UI pre-populate textarea from a file upload
# ---------------------------------------------------------------------------

class ExtractTextAPIView(APIView):
    """
    Extract plain text from an uploaded image or PDF attachment.
    Returns the extracted text so the UI can populate the email textarea
    before classification.
    """
    permission_classes = [IsAuthenticated]
    parser_classes     = [MultiPartParser, FormParser]

    @extend_schema(summary="Extract text from image or PDF attachment", tags=["classify"])
    def post(self, request, *args, **kwargs):
        attachment = request.FILES.get('attachment')
        if not attachment:
            return Response(
                {"error": "No file uploaded. Send file as multipart field 'attachment'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        extracted, error = extract_text_from_file(attachment)

        if error and not extracted:
            return Response({"error": error}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        detected_lang = detect_language(extracted) if extracted else 'unknown'

        return Response({
            "extracted_text":    extracted,
            "char_count":        len(extracted),
            "detected_language": detected_lang,
            "filename":          attachment.name,
            "warning":           error if error else None,
        }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Model Status
# ---------------------------------------------------------------------------

class ModelStatusAPIView(APIView):
    """Returns information about the currently loaded ML model."""
    permission_classes = [IsAuthenticated]

    @extend_schema(summary="Get deployed model information")
    def get(self, request, *args, **kwargs):
        classifier = ml_config.get_classifier()
        return Response({
            "model_loaded":      classifier is not None,
            "model_name":        getattr(ml_config, 'model_name', None),
            "loaded_at":         getattr(ml_config, 'loaded_at', None),
            "transformer_name":  getattr(ml_config, 'transformer_name', None),
            "classifier_type":   type(classifier).__name__ if classifier else None,
        }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Health Check  (public — used by Docker, Nginx, load balancers)
# ---------------------------------------------------------------------------

class HealthCheckAPIView(APIView):
    """
    Public liveness and readiness probe.
    Returns 200 when both the database and the ML model are operational.
    Returns 503 when either component is down.
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(summary="Service health check (public)", tags=["ops"])
    def get(self, request, *args, **kwargs):
        # Database check
        try:
            connection.ensure_connection()
            db_ok = True
            db_status = "ok"
        except Exception as exc:
            db_ok = False
            db_status = f"error: {exc}"
            logger.error(f"Health check: DB error — {exc}")

        # ML model check
        model_loaded = ml_config.get_classifier() is not None

        healthy = db_ok and model_loaded
        http_status = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE

        return Response({
            "status":       "healthy" if healthy else "degraded",
            "database":     db_status,
            "model_loaded": model_loaded,
            "model_name":   getattr(ml_config, 'model_name', None),
            "loaded_at":    getattr(ml_config, 'loaded_at', None),
        }, status=http_status)
