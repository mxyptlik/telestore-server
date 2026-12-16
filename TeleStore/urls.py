"""
URL configuration for TeleStore project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from core.health import liveness, readiness
from core.views import serve_react_app

urlpatterns = [
    path('healthz/', liveness, name='liveness'),
    path('readyz/', readiness, name='readiness'),
    path('admin/', admin.site.urls),
    path('api/v1/ops/', include('operations.urls')),
    path('owner/', serve_react_app, name='owner_console'),
    path('', include('core.urls')),
    path('files/', include('files.urls')),
    path('auth/', include('authentication.urls')),
    # Final catch-all for React SPA
    path('<path:resource>', serve_react_app),
]
