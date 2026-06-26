from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from ml_service.views import apply_header_signals, normalize_email_text

from .models import ClassificationFeedback, EmailClassification, UserFilterRule


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_user(username="testuser", password="StrongPass123!"):
    return User.objects.create_user(username=username, password=password)


def make_classification(user, text="Test email body", label="ham", confidence=0.9, rule_applied=False):
    return EmailClassification.objects.create(
        user=user,
        email_text=text,
        classified_as=label,
        prediction_confidence=confidence,
        rule_applied=rule_applied,
    )


# ---------------------------------------------------------------------------
# Auth Views
# ---------------------------------------------------------------------------

class RegisterViewTests(TestCase):
    def test_register_get(self):
        response = self.client.get(reverse('register'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'form')

    def test_register_creates_user_and_redirects(self):
        response = self.client.post(reverse('register'), {
            'username': 'newuser',
            'password1': 'SuperSecure99!',
            'password2': 'SuperSecure99!',
        })
        self.assertRedirects(response, reverse('dashboard'))
        self.assertTrue(User.objects.filter(username='newuser').exists())

    def test_register_bad_passwords_shows_form(self):
        response = self.client.post(reverse('register'), {
            'username': 'newuser',
            'password1': 'abc',
            'password2': 'xyz',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username='newuser').exists())


class LoginViewTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_login_get(self):
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, 200)

    def test_login_valid(self):
        response = self.client.post(reverse('login'), {
            'username': 'testuser',
            'password': 'StrongPass123!',
        })
        self.assertRedirects(response, reverse('dashboard'))

    def test_login_invalid_credentials(self):
        response = self.client.post(reverse('login'), {
            'username': 'testuser',
            'password': 'wrongpassword',
        })
        self.assertEqual(response.status_code, 200)

    def test_logout_redirects_to_login(self):
        self.client.login(username='testuser', password='StrongPass123!')
        response = self.client.post(reverse('logout'))
        self.assertRedirects(response, reverse('login'))


# ---------------------------------------------------------------------------
# Dashboard Privacy
# ---------------------------------------------------------------------------

class DashboardPrivacyTests(TestCase):
    def setUp(self):
        self.user_a = make_user("alice")
        self.user_b = make_user("bob")
        self.alice_clf = make_classification(self.user_a, text="Alice's email")
        self.bob_clf = make_classification(self.user_b, text="Bob's email")

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse('dashboard'))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('dashboard')}")

    def test_dashboard_shows_only_own_classifications(self):
        self.client.login(username='alice', password='StrongPass123!')
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alice's email")
        self.assertNotContains(response, "Bob's email")

    def test_dashboard_stats_are_user_scoped(self):
        self.client.login(username='alice', password='StrongPass123!')
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.context['total'], 1)

    def test_dashboard_does_not_show_system_classifications(self):
        # System classification (user=None)
        EmailClassification.objects.create(
            user=None,
            email_text="System processed email",
            classified_as='spam',
            prediction_confidence=0.99,
        )
        self.client.login(username='alice', password='StrongPass123!')
        response = self.client.get(reverse('dashboard'))
        self.assertNotContains(response, "System processed email")


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------

class FeedbackTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.other_user = make_user("other")
        self.clf = make_classification(self.user)
        self.client.login(username='testuser', password='StrongPass123!')

    def _post_feedback(self, clf_id, is_correct=True, comment=""):
        return self.client.post(
            reverse('submit_feedback', args=[clf_id]),
            data={'is_correct': is_correct, 'user_comment': comment},
            content_type='application/json',
        )

    def test_feedback_success(self):
        response = self._post_feedback(self.clf.id, is_correct=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'success')
        self.clf.refresh_from_db()
        self.assertTrue(self.clf.is_feedback_provided)

    def test_feedback_duplicate_rejected(self):
        self._post_feedback(self.clf.id, is_correct=True)
        response = self._post_feedback(self.clf.id, is_correct=False)
        self.assertEqual(response.status_code, 400)

    def test_feedback_other_user_classification_forbidden(self):
        other_clf = make_classification(self.other_user)
        response = self._post_feedback(other_clf.id, is_correct=True)
        self.assertEqual(response.status_code, 403)

    def test_feedback_system_classification_allowed(self):
        # Bug fix: system classifications (user=None) should accept feedback
        system_clf = EmailClassification.objects.create(
            user=None,
            email_text="Postfix processed email",
            classified_as='spam',
            prediction_confidence=0.95,
        )
        response = self._post_feedback(system_clf.id, is_correct=False)
        self.assertEqual(response.status_code, 200)

    def test_feedback_invalid_content_type(self):
        response = self.client.post(
            reverse('submit_feedback', args=[self.clf.id]),
            data={'is_correct': True},
        )
        self.assertEqual(response.status_code, 400)

    def test_feedback_invalid_json(self):
        response = self.client.post(
            reverse('submit_feedback', args=[self.clf.id]),
            data="not valid json",
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_feedback_requires_login(self):
        self.client.logout()
        response = self._post_feedback(self.clf.id)
        self.assertEqual(response.status_code, 302)


# ---------------------------------------------------------------------------
# Filter Rules
# ---------------------------------------------------------------------------

class FilterRuleTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.login(username='testuser', password='StrongPass123!')

    def test_filter_rules_page_loads(self):
        response = self.client.get(reverse('filter_rules'))
        self.assertEqual(response.status_code, 200)

    def test_add_blacklist_keyword_rule(self):
        response = self.client.post(reverse('add_filter_rule'), {
            'rule_type': 'blacklist',
            'rule_category': 'keyword',
            'value': 'free money',
        })
        self.assertRedirects(response, reverse('filter_rules'))
        self.assertTrue(
            UserFilterRule.objects.filter(
                user=self.user, rule_type='blacklist',
                rule_category='keyword', value='free money'
            ).exists()
        )

    def test_add_whitelist_domain_rule(self):
        self.client.post(reverse('add_filter_rule'), {
            'rule_type': 'whitelist',
            'rule_category': 'domain',
            'value': 'mycompany.com',
        })
        self.assertTrue(
            UserFilterRule.objects.filter(value='mycompany.com').exists()
        )

    def test_duplicate_rule_not_created(self):
        self.client.post(reverse('add_filter_rule'), {
            'rule_type': 'blacklist',
            'rule_category': 'keyword',
            'value': 'win prize',
        })
        self.client.post(reverse('add_filter_rule'), {
            'rule_type': 'blacklist',
            'rule_category': 'keyword',
            'value': 'win prize',
        })
        self.assertEqual(
            UserFilterRule.objects.filter(user=self.user, value='win prize').count(), 1
        )

    def test_toggle_rule_active_state(self):
        rule = UserFilterRule.objects.create(
            user=self.user, rule_type='blacklist',
            rule_category='keyword', value='casino'
        )
        self.client.post(reverse('toggle_filter_rule', args=[rule.id]))
        rule.refresh_from_db()
        self.assertFalse(rule.is_active)

        self.client.post(reverse('toggle_filter_rule', args=[rule.id]))
        rule.refresh_from_db()
        self.assertTrue(rule.is_active)

    def test_delete_rule(self):
        rule = UserFilterRule.objects.create(
            user=self.user, rule_type='blacklist',
            rule_category='sender', value='bad@spam.com'
        )
        self.client.post(reverse('delete_filter_rule', args=[rule.id]))
        self.assertFalse(UserFilterRule.objects.filter(id=rule.id).exists())

    def test_cannot_toggle_other_users_rule(self):
        other = make_user("hacker")
        rule = UserFilterRule.objects.create(
            user=other, rule_type='blacklist',
            rule_category='keyword', value='secret'
        )
        response = self.client.post(reverse('toggle_filter_rule', args=[rule.id]))
        self.assertEqual(response.status_code, 404)

    def test_filter_rules_require_login(self):
        self.client.logout()
        response = self.client.get(reverse('filter_rules'))
        self.assertEqual(response.status_code, 302)


# ---------------------------------------------------------------------------
# ML Service API
# ---------------------------------------------------------------------------

class PredictAPITests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.login(username='testuser', password='StrongPass123!')
        self.predict_url = reverse('predict_spam')

    def _mock_ml_config(self):
        mock_model = MagicMock()
        mock_model.predict.return_value = [1]
        mock_model.predict_proba.return_value = [[0.1, 0.9]]
        mock_model.classes_ = ['ham', 'spam']

        mock_transformer = MagicMock()
        mock_transformer.encode.return_value = [[0.1] * 384]

        mock_config = MagicMock()
        mock_config.get_classifier.return_value = mock_model
        mock_config.get_transformer.return_value = mock_transformer
        mock_config.model_name = 'test_model'
        mock_config.loaded_at = '2025-01-01T00:00:00'
        return mock_config

    @patch('ml_service.views.ml_config')
    def test_predict_spam(self, mock_config):
        mock_config.get_classifier.return_value = self._mock_ml_config().get_classifier()
        mock_config.get_transformer.return_value = self._mock_ml_config().get_transformer()

        response = self.client.post(
            self.predict_url,
            data={'email_text': 'Congratulations! You won a free prize! Click here!'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('prediction', data)
        self.assertIn('confidence', data)
        self.assertIn('classification_id', data)

    def test_predict_missing_text_returns_400(self):
        response = self.client.post(
            self.predict_url,
            data={},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_predict_requires_auth(self):
        self.client.logout()
        response = self.client.post(
            self.predict_url,
            data={'email_text': 'Some email'},
            content_type='application/json',
        )
        self.assertIn(response.status_code, [401, 403])

    @patch('ml_service.views.ml_config')
    def test_predict_applies_blacklist_keyword_rule(self, mock_config):
        UserFilterRule.objects.create(
            user=self.user, rule_type='blacklist',
            rule_category='keyword', value='win a million'
        )
        mock_config.get_classifier.return_value = MagicMock()
        mock_config.get_transformer.return_value = MagicMock()

        response = self.client.post(
            self.predict_url,
            data={'email_text': 'You can win a million dollars today!'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['prediction'], 'spam')
        self.assertTrue(data.get('rule_applied'))
        # ML model should NOT have been called
        mock_config.get_classifier.return_value.predict.assert_not_called()

    @patch('ml_service.views.ml_config')
    def test_predict_whitelist_overrides_blacklist(self, mock_config):
        UserFilterRule.objects.create(
            user=self.user, rule_type='blacklist',
            rule_category='keyword', value='free'
        )
        UserFilterRule.objects.create(
            user=self.user, rule_type='whitelist',
            rule_category='domain', value='mybank.com'
        )
        mock_config.get_classifier.return_value = MagicMock()
        mock_config.get_transformer.return_value = MagicMock()

        response = self.client.post(
            self.predict_url,
            data={
                'email_text': 'Your free statement is ready.',
                'sender_email': 'noreply@mybank.com',
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['prediction'], 'ham')

    @patch('ml_service.views.ml_config')
    def test_model_status_endpoint(self, mock_config):
        mock_config.model_name = 'best_model_20250811.pkl'
        mock_config.loaded_at = '2025-08-11T15:00:00'
        mock_config.get_classifier.return_value = MagicMock()

        response = self.client.get(reverse('model_status'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('model_loaded', data)
        self.assertIn('model_name', data)


# ---------------------------------------------------------------------------
# Model Tests
# ---------------------------------------------------------------------------

class UserFilterRuleModelTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_str_representation(self):
        rule = UserFilterRule(
            user=self.user,
            rule_type='blacklist',
            rule_category='keyword',
            value='free money',
            is_active=True,
        )
        self.assertIn('blacklist', str(rule))
        self.assertIn('free money', str(rule))

    def test_unique_together_constraint(self):
        from django.db import IntegrityError
        UserFilterRule.objects.create(
            user=self.user, rule_type='blacklist',
            rule_category='keyword', value='spam'
        )
        with self.assertRaises(IntegrityError):
            UserFilterRule.objects.create(
                user=self.user, rule_type='blacklist',
                rule_category='keyword', value='spam'
            )

    def test_email_classification_str_system(self):
        clf = EmailClassification.objects.create(
            user=None,
            email_text="Test",
            classified_as='spam',
        )
        self.assertIn("System", str(clf))


# ---------------------------------------------------------------------------
# Adversarial Robustness Tests
# ---------------------------------------------------------------------------

class TextNormalizationTests(TestCase):
    """Verify that adversarial obfuscation tricks are neutralised before embedding."""

    def test_unicode_lookalikes_normalised(self):
        # € → e, ₣ → F etc.
        result = normalize_email_text("fr€€ m0n€y")
        self.assertNotIn('€', result)

    def test_spaced_out_words_collapsed(self):
        # Spammers put spaces between every letter to evade keyword filters
        result = normalize_email_text("f r e e  m o n e y")
        self.assertNotIn('f r e e', result)
        self.assertLess(result.count(' '), 5)

    def test_zero_width_chars_removed(self):
        # Zero-width space (U+200B) injected between characters
        result = normalize_email_text("free​money")
        self.assertNotIn('​', result)

    def test_excessive_whitespace_collapsed(self):
        result = normalize_email_text("win   a   prize   now")
        self.assertNotIn('   ', result)

    def test_normal_text_unchanged(self):
        text = "Hello, please find the invoice attached."
        result = normalize_email_text(text)
        self.assertEqual(result, text)


class AdversarialFilterRuleTests(TestCase):
    """Verify that filter rules still catch obfuscated spam after normalisation."""

    def setUp(self):
        self.user = make_user()
        self.client.login(username='testuser', password='StrongPass123!')
        UserFilterRule.objects.create(
            user=self.user, rule_type='blacklist',
            rule_category='keyword', value='free money'
        )

    @patch('ml_service.views.ml_config')
    def test_unicode_obfuscation_caught_by_rule(self, mock_config):
        """'fr€€ m0n€y' should normalise to 'free money' and hit the rule."""
        mock_config.get_classifier.return_value = MagicMock()
        mock_config.get_transformer.return_value = MagicMock()

        response = self.client.post(
            reverse('predict_spam'),
            data={'email_text': 'Claim your fr€€ m0n€y today!'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['prediction'], 'spam')
        self.assertTrue(data['rule_applied'])

    @patch('ml_service.views.ml_config')
    def test_spaced_letters_caught_by_rule(self, mock_config):
        """'f r e e  m o n e y' should normalise and trigger the keyword rule."""
        mock_config.get_classifier.return_value = MagicMock()
        mock_config.get_transformer.return_value = MagicMock()

        response = self.client.post(
            reverse('predict_spam'),
            data={'email_text': 'Get your f r e e  m o n e y right now!'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['prediction'], 'spam')


# ---------------------------------------------------------------------------
# Email Header Signal Tests
# ---------------------------------------------------------------------------

class HeaderSignalTests(TestCase):
    """Unit tests for SPF/DKIM confidence adjustment logic."""

    def test_both_fail_escalates_borderline_ham(self):
        label, conf = apply_header_signals('ham', 0.60, spf_pass=False, dkim_pass=False)
        self.assertEqual(label, 'spam')
        self.assertGreater(conf, 0.5)

    def test_both_fail_does_not_escalate_confident_ham(self):
        # If ML is very confident (0.95) even with failed headers, trust the model
        label, conf = apply_header_signals('ham', 0.95, spf_pass=False, dkim_pass=False)
        self.assertEqual(label, 'ham')

    def test_both_pass_deescalates_borderline_spam(self):
        label, conf = apply_header_signals('spam', 0.55, spf_pass=True, dkim_pass=True)
        self.assertEqual(label, 'ham')

    def test_both_pass_does_not_deescalate_confident_spam(self):
        # High-confidence spam stays spam even with valid headers
        label, conf = apply_header_signals('spam', 0.97, spf_pass=True, dkim_pass=True)
        self.assertEqual(label, 'spam')

    def test_no_headers_returns_unchanged(self):
        label, conf = apply_header_signals('spam', 0.80, spf_pass=None, dkim_pass=None)
        self.assertEqual(label, 'spam')
        self.assertEqual(conf, 0.80)

    def test_mixed_signals_no_adjustment(self):
        # Only one fails — not enough signal to override
        label, conf = apply_header_signals('ham', 0.60, spf_pass=True, dkim_pass=False)
        self.assertEqual(label, 'ham')


# ---------------------------------------------------------------------------
# Health Check Tests
# ---------------------------------------------------------------------------

class HealthCheckTests(TestCase):

    def test_health_check_is_public(self):
        """No login required — Docker/Nginx must be able to call it."""
        response = self.client.get(reverse('health_check_ml'))
        self.assertIn(response.status_code, [200, 503])

    @patch('ml_service.views.ml_config')
    def test_health_returns_200_when_model_loaded(self, mock_config):
        mock_config.get_classifier.return_value = MagicMock()
        mock_config.model_name = 'best_model_test.pkl'
        mock_config.loaded_at = '2025-01-01T00:00:00+00:00'
        response = self.client.get(reverse('health_check_ml'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'healthy')
        self.assertTrue(data['model_loaded'])
        self.assertTrue(data['database'] == 'ok')

    @patch('ml_service.views.ml_config')
    def test_health_returns_503_when_model_not_loaded(self, mock_config):
        mock_config.get_classifier.return_value = None
        mock_config.model_name = None
        mock_config.loaded_at = None
        response = self.client.get(reverse('health_check_ml'))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['status'], 'degraded')
