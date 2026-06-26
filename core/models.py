from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MaxLengthValidator


class EmailClassification(models.Model):
    CLASSIFICATION_CHOICES = [
        ('ham', 'Ham'),
        ('spam', 'Spam'),
    ]
    SOURCE_CHOICES = [
        ('manual', 'Manual'),
        ('imap',   'IMAP Scanner'),
        ('bulk',   'Bulk Upload'),
    ]

    user = models.ForeignKey(
        User, on_delete=models.CASCADE,
        related_name='email_classifications', null=True, blank=True
    )
    email_text = models.TextField(validators=[MaxLengthValidator(50000)])
    classified_as = models.CharField(max_length=10, choices=CLASSIFICATION_CHOICES)
    prediction_confidence = models.FloatField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    is_feedback_provided = models.BooleanField(default=False)
    rule_applied = models.BooleanField(default=False)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default='manual')
    imap_message_id = models.CharField(max_length=500, blank=True, null=True, db_index=True)

    def __str__(self):
        username = self.user.username if self.user else "System"
        return f"{username} - {self.classified_as} ({self.timestamp.strftime('%Y-%m-%d %H:%M')})"

    class Meta:
        ordering = ['-timestamp']


class ClassificationFeedback(models.Model):
    classification = models.OneToOneField(
        EmailClassification, on_delete=models.CASCADE, related_name='feedback'
    )
    is_correct = models.BooleanField(help_text="Was the classification correct?")
    user_comment = models.TextField(blank=True, null=True)
    feedback_timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Feedback for {self.classification} - Correct: {self.is_correct}"

    class Meta:
        verbose_name_plural = "Classification Feedback"


class IMAPAccount(models.Model):
    PROVIDER_CHOICES = [
        ('gmail',   'Gmail'),
        ('outlook', 'Outlook / Hotmail'),
        ('yahoo',   'Yahoo Mail'),
        ('custom',  'Custom IMAP Server'),
    ]

    user                  = models.OneToOneField(User, on_delete=models.CASCADE, related_name='imap_account')
    provider              = models.CharField(max_length=10, choices=PROVIDER_CHOICES, default='gmail')
    imap_host             = models.CharField(max_length=255, blank=True, help_text='Only for Custom provider')
    imap_port             = models.IntegerField(default=993)
    username              = models.CharField(max_length=255, help_text='Your full email address')
    password              = models.CharField(max_length=500, help_text='Use an App Password, not your account password')
    folder                = models.CharField(max_length=100, default='INBOX')
    scan_unread_only      = models.BooleanField(default=True)
    is_active             = models.BooleanField(default=True)
    last_scanned_at       = models.DateTimeField(null=True, blank=True)
    emails_scanned_total  = models.IntegerField(default=0)
    created_at            = models.DateTimeField(auto_now_add=True)
    updated_at            = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.user.username} — {self.get_provider_display()} ({self.username})'

    class Meta:
        verbose_name = 'IMAP Account'


class UserFilterRule(models.Model):
    RULE_TYPE_CHOICES = [
        ('blacklist', 'Blacklist'),
        ('whitelist', 'Whitelist'),
    ]
    RULE_CATEGORY_CHOICES = [
        ('sender', 'Sender Email'),
        ('domain', 'Sender Domain'),
        ('keyword', 'Keyword in Body'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='filter_rules')
    rule_type = models.CharField(max_length=10, choices=RULE_TYPE_CHOICES)
    rule_category = models.CharField(max_length=10, choices=RULE_CATEGORY_CHOICES)
    value = models.CharField(max_length=255, help_text="Email address, domain, or keyword to match")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'rule_type', 'rule_category', 'value')
        ordering = ['rule_type', 'rule_category', 'value']

    def __str__(self):
        status = "active" if self.is_active else "inactive"
        return f"{self.user.username} | {self.rule_type} {self.rule_category}: '{self.value}' ({status})"
