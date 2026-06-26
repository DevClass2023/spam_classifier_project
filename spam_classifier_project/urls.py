from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

from ml_service.views import HealthCheckAPIView

urlpatterns = [
    path('admin/',    admin.site.urls),
    path('accounts/', include('django.contrib.auth.urls')),
    path('core/',     include('core.urls')),
    path('api/ml/',   include('ml_service.urls')),

    # Public health check (used by Docker, Nginx, load balancers)
    path('health/', HealthCheckAPIView.as_view(), name='health_check'),

    # OpenAPI schema + interactive docs
    path('api/schema/',        SpectacularAPIView.as_view(),        name='api_schema'),
    path('api/docs/',          SpectacularSwaggerView.as_view(url_name='api_schema'), name='swagger_ui'),
    path('api/docs/redoc/',    SpectacularRedocView.as_view(url_name='api_schema'),   name='redoc'),

    # Root redirect
    path('', RedirectView.as_view(url='core/login/', permanent=False)),
]
