from django.conf import settings
from django.contrib.auth import views as auth
from django.urls import path, re_path

from . import cloud_sync, mobile, views
from .forms import ResetPasswordForm, ResetRequestForm

urlpatterns = [
    path("health/", cloud_sync.health, name="sync-health"),
    path("api/v1/sync/", cloud_sync.sync, name="firebase-sync"),
    path("", views.desk, name="desk"),
    path("sign-in/", views.SignInView.as_view(), name="sign-in"),
    path("register/", views.register, name="register"),
    path("sign-out/", views.sign_out, name="sign-out"),
    path("owner/usage/", views.usage, name="usage"),
    path("api/mobile/auth/", mobile.authenticate_mobile, name="mobile-auth"),
    path("api/mobile/sync/", mobile.sync, name="mobile-sync"),
    path("api/mobile/sign-out/", mobile.sign_out, name="mobile-sign-out"),
    path("api/progress/", views.progress, name="progress"),
    path("api/study/", views.record_study, name="record-study"),
]
if settings.PASSWORD_RESET_ENABLED:
    urlpatterns += [
        path("password-reset/", views.ResetRequestView.as_view(
            form_class=ResetRequestForm,
            template_name="account.html",
            email_template_name="reset_email.txt",
            subject_template_name="reset_subject.txt",
            extra_context={"reset_request": True},
        ), name="password_reset"),
        path("password-reset/sent/", auth.PasswordResetDoneView.as_view(
            template_name="message.html",
            extra_context={"title": "Check your inbox", "message": "If an account uses that address, a reset link has been sent."},
        ), name="password_reset_done"),
        path("password-reset/<uidb64>/<token>/", auth.PasswordResetConfirmView.as_view(
            form_class=ResetPasswordForm,
            template_name="account.html",
            extra_context={"reset_confirm": True},
        ), name="password_reset_confirm"),
        path("password-reset/complete/", auth.PasswordResetCompleteView.as_view(
            template_name="message.html",
            extra_context={"title": "Password updated", "message": "You can now sign in using your new password."},
        ), name="password_reset_complete"),
    ]
urlpatterns += [re_path(r"^(?P<path>.+)$", views.asset, name="asset")]
if settings.API_ONLY:
    urlpatterns = [path("health/", cloud_sync.health), path("api/v1/sync/", cloud_sync.sync)]
