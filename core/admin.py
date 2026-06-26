from django.contrib import admin
from .models import EmailClassification, ClassificationFeedback, UserFilterRule


@admin.register(EmailClassification)
class EmailClassificationAdmin(admin.ModelAdmin):
    list_display = ('user', 'classified_as', 'prediction_confidence', 'timestamp', 'is_feedback_provided', 'rule_applied')
    list_filter = ('classified_as', 'is_feedback_provided', 'rule_applied', 'timestamp')
    search_fields = ('user__username', 'email_text')
    raw_id_fields = ('user',)
    readonly_fields = ('timestamp',)


@admin.register(ClassificationFeedback)
class ClassificationFeedbackAdmin(admin.ModelAdmin):
    list_display = ('classification', 'is_correct', 'feedback_timestamp')
    list_filter = ('is_correct', 'feedback_timestamp')
    search_fields = ('classification__email_text',)
    readonly_fields = ('feedback_timestamp',)


@admin.register(UserFilterRule)
class UserFilterRuleAdmin(admin.ModelAdmin):
    list_display = ('user', 'rule_type', 'rule_category', 'value', 'is_active', 'created_at')
    list_filter = ('rule_type', 'rule_category', 'is_active')
    search_fields = ('user__username', 'value')
    raw_id_fields = ('user',)
    list_editable = ('is_active',)
    readonly_fields = ('created_at',)
