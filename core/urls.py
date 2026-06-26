from django.urls import path
from . import views

urlpatterns = [
    path('register/', views.register_view, name='register'),
    path('login/',    views.login_view,    name='login'),
    path('logout/',   views.logout_view,   name='logout'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('classify/', views.classify_email_view, name='classify_email'),
    path('feedback/<int:classification_id>/', views.submit_feedback, name='submit_feedback'),

    # Filter rules
    path('filter-rules/',                           views.filter_rules_view,   name='filter_rules'),
    path('filter-rules/add/',                       views.add_filter_rule,     name='add_filter_rule'),
    path('filter-rules/<int:rule_id>/toggle/',      views.toggle_filter_rule,  name='toggle_filter_rule'),
    path('filter-rules/<int:rule_id>/delete/',      views.delete_filter_rule,  name='delete_filter_rule'),

    # IMAP auto-scanner
    path('imap-scanner/', views.imap_scanner_view, name='imap_scanner'),

    # Bulk classify
    path('bulk-classify/', views.bulk_classify_view, name='bulk_classify'),

    # Export history
    path('export-history/', views.export_history_view, name='export_history'),

    # Model performance (staff only)
    path('model-performance/', views.model_performance_view, name='model_performance'),
]
