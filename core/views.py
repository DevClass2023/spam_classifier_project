import csv
import io
import json
import logging
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ml_service.config import ml_config
from .forms import FeedbackForm, FilterRuleForm, IMAPAccountForm
from .models import ClassificationFeedback, EmailClassification, IMAPAccount, UserFilterRule

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# AUTH
# ---------------------------------------------------------------------------

def register_view(request):
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            logger.info(f"New user registered: {user.username}")
            return redirect('dashboard')
        logger.warning(f"Registration failed for {request.POST.get('username')}: {form.errors}")
    else:
        form = UserCreationForm()
    return render(request, 'core/register.html', {'form': form})


def login_view(request):
    if request.method == 'POST':
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            logger.info(f"User logged in: {user.username}")
            return redirect('dashboard')
        logger.warning(f"Login failed for {request.POST.get('username')}: {form.errors}")
    else:
        form = AuthenticationForm()
    return render(request, 'core/login.html', {'form': form})


@login_required
def logout_view(request):
    logger.info(f"User logged out: {request.user.username}")
    logout(request)
    return redirect('login')


# ---------------------------------------------------------------------------
# DASHBOARD
# ---------------------------------------------------------------------------

@login_required
def dashboard_view(request):
    # Privacy fix: show only this user's classifications
    user_classifications = EmailClassification.objects.filter(
        user=request.user
    ).order_by('-timestamp')

    paginator = Paginator(user_classifications, 10)
    page_number = request.GET.get('page')
    classifications = paginator.get_page(page_number)

    total      = user_classifications.count()
    spam_count = user_classifications.filter(classified_as='spam').count()
    ham_count  = user_classifications.filter(classified_as='ham').count()

    # Chart data — last 14 days
    today = datetime.now(timezone.utc).date()
    days  = [today - timedelta(days=i) for i in range(13, -1, -1)]
    daily_qs = (
        user_classifications
        .filter(timestamp__date__gte=days[0])
        .annotate(day=TruncDate('timestamp'))
        .values('day', 'classified_as')
        .annotate(n=Count('id'))
    )
    daily_map: dict = {}
    for row in daily_qs:
        key = str(row['day'])
        daily_map.setdefault(key, {'spam': 0, 'ham': 0})
        daily_map[key][row['classified_as']] = row['n']

    chart_labels = json.dumps([d.strftime('%b %d') for d in days])
    chart_spam   = json.dumps([daily_map.get(str(d), {}).get('spam', 0) for d in days])
    chart_ham    = json.dumps([daily_map.get(str(d), {}).get('ham',  0) for d in days])

    return render(request, 'core/dashboard.html', {
        'classifications': classifications,
        'total':       total,
        'spam_count':  spam_count,
        'ham_count':   ham_count,
        'chart_labels': chart_labels,
        'chart_spam':   chart_spam,
        'chart_ham':    chart_ham,
    })


@login_required
def classify_email_view(request):
    return render(request, 'core/classify_email.html')


# ---------------------------------------------------------------------------
# FEEDBACK
# ---------------------------------------------------------------------------

@login_required
@require_POST
def submit_feedback(request, classification_id):
    if request.headers.get('content-type') != 'application/json':
        return JsonResponse({'status': 'error', 'message': 'Expected application/json'}, status=400)

    try:
        data = json.loads(request.body)
        is_correct = data.get('is_correct')
        user_comment = data.get('user_comment', '').strip()
    except json.JSONDecodeError:
        logger.warning(f"Feedback: Invalid JSON from {request.user.username}")
        return JsonResponse({'status': 'error', 'message': 'Invalid JSON.'}, status=400)

    # Bug fix: don't filter by user — system classifications have user=None
    classification = get_object_or_404(EmailClassification, id=classification_id)

    # Authorization: only the owning user may give feedback (admins may always)
    if classification.user is not None and classification.user != request.user and not request.user.is_staff:
        logger.warning(
            f"Feedback: User {request.user.username} tried to give feedback on "
            f"classification {classification_id} owned by another user."
        )
        return JsonResponse({'status': 'error', 'message': 'Not authorized.'}, status=403)

    if classification.is_feedback_provided:
        return JsonResponse({'status': 'error', 'message': 'Feedback already submitted.'}, status=400)

    form = FeedbackForm({'is_correct': is_correct, 'user_comment': user_comment})
    if form.is_valid():
        feedback = form.save(commit=False)
        feedback.classification = classification
        feedback.save()

        classification.is_feedback_provided = True
        classification.save()

        logger.info(
            f"Feedback: {request.user.username} submitted feedback for "
            f"classification {classification_id}: correct={is_correct}"
        )

        # Active learning: check if correction threshold is reached
        if not is_correct:
            _check_retrain_threshold()

        return JsonResponse({'status': 'success', 'message': 'Feedback submitted.'})

    logger.warning(
        f"Feedback: Form validation failed for {request.user.username}, "
        f"classification {classification_id}: {form.errors.as_json()}"
    )
    return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)


def _check_retrain_threshold():
    threshold = getattr(settings, 'ACTIVE_LEARNING_CORRECTION_THRESHOLD', 50)
    correction_count = ClassificationFeedback.objects.filter(is_correct=False).count()
    if correction_count >= threshold and correction_count % threshold == 0:
        logger.warning(
            f"ACTIVE LEARNING: {correction_count} corrections accumulated. "
            f"Run: python manage.py retrain_from_feedback"
        )


# ---------------------------------------------------------------------------
# FILTER RULES (blacklist / whitelist)
# ---------------------------------------------------------------------------

@login_required
def filter_rules_view(request):
    rules = UserFilterRule.objects.filter(user=request.user)
    form = FilterRuleForm()
    return render(request, 'core/filter_rules.html', {'rules': rules, 'form': form})


@login_required
@require_POST
def add_filter_rule(request):
    form = FilterRuleForm(request.POST)
    if form.is_valid():
        rule = form.save(commit=False)
        rule.user = request.user

        # Check for duplicate before save
        if UserFilterRule.objects.filter(
            user=request.user,
            rule_type=rule.rule_type,
            rule_category=rule.rule_category,
            value=rule.value,
        ).exists():
            messages.warning(request, "That rule already exists.")
        else:
            rule.save()
            messages.success(
                request,
                f"Rule added: {rule.get_rule_type_display()} "
                f"{rule.get_rule_category_display()} '{rule.value}'."
            )
            logger.info(
                f"FilterRule: {request.user.username} added {rule.rule_type} "
                f"{rule.rule_category} '{rule.value}'"
            )
    else:
        messages.error(request, f"Invalid rule: {form.errors.as_text()}")

    return redirect('filter_rules')


@login_required
@require_POST
def toggle_filter_rule(request, rule_id):
    rule = get_object_or_404(UserFilterRule, id=rule_id, user=request.user)
    rule.is_active = not rule.is_active
    rule.save()
    state = "activated" if rule.is_active else "deactivated"
    messages.success(request, f"Rule {state}: '{rule.value}'.")
    return redirect('filter_rules')


@login_required
@require_POST
def delete_filter_rule(request, rule_id):
    rule = get_object_or_404(UserFilterRule, id=rule_id, user=request.user)
    value = rule.value
    rule.delete()
    messages.success(request, f"Rule deleted: '{value}'.")
    logger.info(f"FilterRule: {request.user.username} deleted rule '{value}'")
    return redirect('filter_rules')


# ---------------------------------------------------------------------------
# Admin Model Performance Dashboard
# ---------------------------------------------------------------------------

@login_required
def model_performance_view(request):
    if not request.user.is_staff:
        messages.error(request, "Access restricted to staff members.")
        return redirect('dashboard')

    total_classifications = EmailClassification.objects.count()
    total_feedback        = ClassificationFeedback.objects.count()
    correct_count         = ClassificationFeedback.objects.filter(is_correct=True).count()
    incorrect_count       = ClassificationFeedback.objects.filter(is_correct=False).count()

    field_accuracy = round((correct_count / total_feedback) * 100, 1) if total_feedback else None
    feedback_rate  = round((total_feedback / total_classifications) * 100, 1) if total_classifications else 0

    recent_corrections = (
        ClassificationFeedback.objects
        .filter(is_correct=False)
        .select_related('classification', 'classification__user')
        .order_by('-feedback_timestamp')[:15]
    )

    label_counts = (
        EmailClassification.objects
        .values('classified_as')
        .annotate(count=Count('id'))
    )

    rule_count = EmailClassification.objects.filter(rule_applied=True).count()
    ml_count   = EmailClassification.objects.filter(rule_applied=False).count()

    classifier = ml_config.get_classifier()
    return render(request, 'core/model_performance.html', {
        'total_classifications': total_classifications,
        'total_feedback':        total_feedback,
        'correct_count':         correct_count,
        'incorrect_count':       incorrect_count,
        'field_accuracy':        field_accuracy,
        'feedback_rate':         feedback_rate,
        'recent_corrections':    recent_corrections,
        'label_counts':          label_counts,
        'rule_count':            rule_count,
        'ml_count':              ml_count,
        'model_name':            getattr(ml_config, 'model_name', 'Not loaded'),
        'loaded_at':             getattr(ml_config, 'loaded_at', 'N/A'),
        'classifier_type':       type(classifier).__name__ if classifier else 'N/A',
        'correction_threshold':  getattr(settings, 'ACTIVE_LEARNING_CORRECTION_THRESHOLD', 50),
    })


# ---------------------------------------------------------------------------
# IMAP Auto-Scanner
# ---------------------------------------------------------------------------

@login_required
def imap_scanner_view(request):
    try:
        imap_account = request.user.imap_account
    except IMAPAccount.DoesNotExist:
        imap_account = None

    scan_results = []
    scan_error   = ''

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'save':
            form = IMAPAccountForm(request.POST, instance=imap_account)
            if form.is_valid():
                obj = form.save(commit=False)
                obj.user = request.user
                obj.save()
                messages.success(request, 'IMAP settings saved successfully.')
                return redirect('imap_scanner')
            else:
                messages.error(request, f'Invalid settings: {form.errors.as_text()}')

        elif action == 'scan':
            if not imap_account:
                messages.warning(request, 'Configure and save your IMAP settings first.')
            else:
                from .imap_scanner import scan_imap_account
                scan_results, scan_error = scan_imap_account(imap_account, ml_config, request.user)
                if scan_error:
                    messages.error(request, f'Scan failed: {scan_error}')
                elif scan_results:
                    spam_n = sum(1 for r in scan_results if r['prediction'] == 'spam')
                    messages.success(
                        request,
                        f'Scan complete — {len(scan_results)} new email(s) classified '
                        f'({spam_n} spam, {len(scan_results) - spam_n} ham).'
                    )
                else:
                    messages.info(request, 'No new emails found in the selected folder.')

        elif action == 'delete':
            if imap_account:
                imap_account.delete()
                messages.success(request, 'IMAP account disconnected.')
            return redirect('imap_scanner')

        form = IMAPAccountForm(request.POST, instance=imap_account)
    else:
        form = IMAPAccountForm(instance=imap_account)

    recent_imap = (
        EmailClassification.objects
        .filter(user=request.user, source='imap')
        .order_by('-timestamp')[:30]
    )

    return render(request, 'core/imap_scanner.html', {
        'form':         form,
        'imap_account': imap_account,
        'scan_results': scan_results,
        'scan_error':   scan_error,
        'recent_imap':  recent_imap,
    })


# ---------------------------------------------------------------------------
# Bulk Classify
# ---------------------------------------------------------------------------

@login_required
def bulk_classify_view(request):
    results = []
    error   = ''
    file_name = ''

    if request.method == 'POST':
        csv_file = request.FILES.get('csv_file')
        if not csv_file:
            error = 'Please upload a CSV file.'
        elif not csv_file.name.lower().endswith('.csv'):
            error = 'Only .csv files are accepted.'
        elif csv_file.size > 5 * 1024 * 1024:
            error = 'File too large (max 5 MB).'
        else:
            file_name = csv_file.name
            try:
                content = csv_file.read().decode('utf-8', errors='replace')
                reader  = csv.DictReader(io.StringIO(content))
                clf     = ml_config.get_classifier()
                tf      = ml_config.get_transformer()

                if not clf or not tf:
                    error = 'ML model not loaded — restart the server.'
                else:
                    EMAIL_COLS = {'email_text', 'text', 'body', 'email', 'content', 'message'}
                    for i, row in enumerate(reader):
                        if i >= 500:
                            break
                        # find email column (case-insensitive)
                        text = ''
                        for col, val in row.items():
                            if col.lower() in EMAIL_COLS:
                                text = (val or '').strip()
                                break
                        if not text:
                            text = next(iter(row.values()), '').strip()
                        if not text:
                            continue
                        text = text[:50000]
                        emb   = tf.encode([text], convert_to_tensor=False)
                        pred  = str(clf.predict(emb)[0])
                        proba = clf.predict_proba(emb)[0]
                        classes = list(clf.classes_)
                        try:
                            conf = float(proba[classes.index(pred)])
                        except (ValueError, IndexError):
                            conf = float(max(proba))

                        EmailClassification.objects.create(
                            user=request.user,
                            email_text=text,
                            classified_as=pred,
                            prediction_confidence=round(conf, 4),
                            rule_applied=False,
                            source='bulk',
                        )
                        results.append({
                            'row':        i + 1,
                            'snippet':    text[:100],
                            'prediction': pred,
                            'confidence': round(conf * 100, 1),
                        })

                    if results:
                        spam_n = sum(1 for r in results if r['prediction'] == 'spam')
                        messages.success(
                            request,
                            f'Classified {len(results)} email(s): {spam_n} spam, '
                            f'{len(results) - spam_n} ham.'
                        )
                    elif not error:
                        messages.warning(request, 'No email text found in the CSV.')

            except Exception as exc:
                error = f'Error processing file: {exc}'
                logger.exception(f'Bulk classify error for {request.user.username}: {exc}')

        # Download as CSV
        if results and request.POST.get('download') == '1':
            resp = HttpResponse(content_type='text/csv')
            resp['Content-Disposition'] = 'attachment; filename="bulk_results.csv"'
            w = csv.writer(resp)
            w.writerow(['Row', 'Email Snippet', 'Prediction', 'Confidence (%)'])
            for r in results:
                w.writerow([r['row'], r['snippet'], r['prediction'].upper(), r['confidence']])
            return resp

    return render(request, 'core/bulk_classify.html', {
        'results':   results,
        'error':     error,
        'file_name': file_name,
    })


# ---------------------------------------------------------------------------
# Export History
# ---------------------------------------------------------------------------

@login_required
def export_history_view(request):
    qs = (
        EmailClassification.objects
        .filter(user=request.user)
        .order_by('-timestamp')
        .select_related('feedback')
    )
    resp = HttpResponse(content_type='text/csv')
    resp['Content-Disposition'] = 'attachment; filename="spamguard_history.csv"'
    w = csv.writer(resp)
    w.writerow(['Date/Time (UTC)', 'Prediction', 'Confidence (%)', 'Source',
                'Rule Applied', 'Feedback Correct', 'Email Snippet'])
    for c in qs:
        feedback_ok = ''
        if c.is_feedback_provided:
            try:
                feedback_ok = 'Yes' if c.feedback.is_correct else 'No'
            except Exception:
                pass
        w.writerow([
            c.timestamp.strftime('%Y-%m-%d %H:%M'),
            c.classified_as.upper(),
            round((c.prediction_confidence or 0) * 100, 1),
            c.get_source_display(),
            'Yes' if c.rule_applied else 'No',
            feedback_ok,
            c.email_text[:120].replace('\n', ' '),
        ])
    return resp
