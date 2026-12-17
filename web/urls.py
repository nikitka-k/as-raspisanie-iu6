from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView, PasswordChangeDoneView, PasswordChangeView
from django.urls import path

from . import views

urlpatterns = [
    path("catalog/", admin.site.urls),
    path("account/login/", LoginView.as_view(), name="login"),
    path("account/logout/", LogoutView.as_view(), name="logout"),
    path("account/password_change/", PasswordChangeView.as_view(), name="password_change"),
    path("account/password_change/done/", PasswordChangeDoneView.as_view(), name="password_change_done"),
    path("", views.home, name="home"),
    path("teacher/<str:item_type>/", views.teacher_items, name="teacher_items"),
    path("reviews/", views.review_queue, name="review_queue"),
    path("reviews/<str:item_type>/<int:item_id>/", views.review, name="review"),
    path("build/", views.build, name="build"),
    path("jobs/<int:pk>/", views.job, name="job"),
    path("jobs/<int:pk>/stop/", views.stop_job, name="stop_job"),
    path("versions/", views.versions, name="versions"),
    path("versions/<int:pk>/", views.edit_version, name="edit_version"),
    path("versions/<int:pk>/schedule/", views.schedule, name="version_schedule"),
    path("versions/<int:pk>/schedule/<str:fmt>/", views.schedule, name="version_export"),
    path("versions/<int:pk>/quality/", views.quality, name="version_quality"),
    path("schedule/", views.schedule, name="schedule"),
    path("schedule/<str:fmt>/", views.schedule, name="export"),
    path("quality/", views.quality, name="quality"),
    path("import/", views.catalog_import, name="catalog_import"),
    path("audit/", views.audit, name="audit"),
]
