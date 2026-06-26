from django import forms
from .models import ClassificationFeedback, IMAPAccount, UserFilterRule


class FeedbackForm(forms.ModelForm):
    class Meta:
        model = ClassificationFeedback
        fields = ['is_correct', 'user_comment']
        widgets = {
            'user_comment': forms.Textarea(attrs={'rows': 3}),
        }


class FilterRuleForm(forms.ModelForm):
    class Meta:
        model = UserFilterRule
        fields = ['rule_type', 'rule_category', 'value']
        widgets = {
            'value': forms.TextInput(attrs={
                'placeholder': 'e.g. spammer@evil.com, evil.com, or free money',
                'class': 'form-control',
            }),
            'rule_type': forms.Select(attrs={'class': 'form-control'}),
            'rule_category': forms.Select(attrs={'class': 'form-control'}),
        }
        labels = {
            'rule_type': 'Action',
            'rule_category': 'Match On',
            'value': 'Value',
        }
        help_texts = {
            'value': (
                'For Sender Email: full address (user@domain.com). '
                'For Domain: domain only (domain.com). '
                'For Keyword: any word or phrase to look for in the email body.'
            ),
        }

    def clean_value(self):
        value = self.cleaned_data.get('value', '').strip().lower()
        if not value:
            raise forms.ValidationError("Value cannot be empty.")
        return value


class IMAPAccountForm(forms.ModelForm):
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': '•••••••••••••••••'}),
        label='App Password',
        help_text='Use an App Password — NOT your normal account password.',
    )

    class Meta:
        model  = IMAPAccount
        fields = ['provider', 'username', 'password', 'folder', 'scan_unread_only', 'imap_host', 'imap_port']
        widgets = {
            'provider':         forms.Select(attrs={'class': 'form-control'}),
            'username':         forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'you@gmail.com'}),
            'folder':           forms.TextInput(attrs={'class': 'form-control'}),
            'scan_unread_only': forms.CheckboxInput(attrs={'class': 'custom-control-input'}),
            'imap_host':        forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'imap.example.com'}),
            'imap_port':        forms.NumberInput(attrs={'class': 'form-control'}),
        }
        labels = {
            'provider':         'Email Provider',
            'username':         'Email Address',
            'folder':           'Folder to Scan',
            'scan_unread_only': 'Unread emails only',
            'imap_host':        'IMAP Host',
            'imap_port':        'IMAP Port',
        }

    def save(self, commit=True):
        instance = super().save(commit=False)
        # Only overwrite password if a new one was provided
        if not self.cleaned_data.get('password'):
            try:
                instance.password = IMAPAccount.objects.get(pk=instance.pk).password
            except IMAPAccount.DoesNotExist:
                pass
        if commit:
            instance.save()
        return instance
