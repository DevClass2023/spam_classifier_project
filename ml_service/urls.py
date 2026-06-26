from django.urls import path
from .views import (
    ExtractTextAPIView,
    HealthCheckAPIView,
    ModelStatusAPIView,
    PredictSpamAPIView,
)

urlpatterns = [
    path('predict/',      PredictSpamAPIView.as_view(),   name='predict_spam'),
    path('extract-text/', ExtractTextAPIView.as_view(),   name='extract_text'),
    path('status/',       ModelStatusAPIView.as_view(),   name='model_status'),
    path('health/',       HealthCheckAPIView.as_view(),   name='health_check_ml'),
]
