import json
import mimetypes
from datetime import timedelta
from functools import lru_cache
from ipaddress import ip_address

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, PasswordResetView
from django.db import IntegrityError
from django.db.models import Count, F, Q
from django.db.models.functions import Coalesce
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .forms import LoginForm, RegistrationForm
from .models import AuthAttempt, Progress, User


PUBLIC_ASSETS = {"style.css", "theme.css"}
ASSET_PREFIXES = {"fonts": {".ttf", ".woff2"}, "papers": {".jpg", ".jpeg", ".png"}, "notes": {".pdf"}}
PROGRESS_FIELDS = ("bookmark", "revised")


def request_ip(request):
    raw = request.META.get("REMOTE_ADDR", "")
    if settings.TRUST_PROXY:
        raw = request.headers.get("X-Forwarded-For", raw)
    try:
        return str(ip_address(raw.strip()))
    except ValueError:
        return "unknown"


def allow_attempt(request, action, maximum, period=900, identity=""):
    now = timezone.now()
    window = int(now.timestamp()) // period
    expires_at = now + timedelta(seconds=period)
    key = salted_hmac(
        "examdesk.auth.attempt",
        f"{action}:{request_ip(request)}:{window}:{identity}",
        algorithm="sha256",
    ).hexdigest()
    AuthAttempt.objects.get_or_create(key=key, defaults={"expires_at": expires_at})
    return bool(AuthAttempt.objects.filter(key=key, count__lt=maximum).update(count=F("count") + 1))


def limited_response(request, period=900):
    remaining = period - int(timezone.now().timestamp()) % period
    response = render(request, "message.html", {
        "title": "Too many attempts",
        "message": "Wait a few minutes, then try again.",
    }, status=429)
    response["Retry-After"] = str(remaining)
    return response


class SignInView(LoginView):
    authentication_form = LoginForm
    template_name = "account.html"
    redirect_authenticated_user = True

    def get_default_redirect_url(self):
        return "/"

    def post(self, request, *args, **kwargs):
        identity = request.POST.get("username", "").strip().lower()
        if not allow_attempt(request, "login", 200) or not allow_attempt(request, "login-account", 12, identity=identity):
            return limited_response(request)
        return super().post(request, *args, **kwargs)


@method_decorator(never_cache, name="dispatch")
class ResetRequestView(PasswordResetView):
    def post(self, request, *args, **kwargs):
        if not allow_attempt(request, "reset", 10):
            return limited_response(request)
        return super().post(request, *args, **kwargs)


@never_cache
@csrf_protect
@sensitive_post_parameters("password1", "password2")
@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("desk")
    if request.method == "POST" and not allow_attempt(request, "registration", 60):
        return limited_response(request)
    form = RegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            user = form.save()
        except IntegrityError:
            if not User.objects.filter(email=form.cleaned_data["email"]).exists():
                raise
            form.add_error("email", "An account already uses this email. Sign in or reset your password.")
        else:
            login(request, user)
            return redirect("desk")
    return render(request, "account.html", {"form": form, "creating": True})


@never_cache
@require_POST
def sign_out(request):
    logout(request)
    return redirect("sign-in")


@never_cache
@login_required
@ensure_csrf_cookie
@require_GET
def desk(request):
    page = (settings.ASSETS / "index.html").read_text(encoding="utf-8")
    # Keep the same entry point for the Android and file editions.
    owner = "true" if request.user.is_superuser else "false"
    attributes = f'data-hosted="true" data-owner="{owner}" data-csrf="{get_token(request)}"'
    return HttpResponse(page.replace('data-hosted="false"', attributes, 1))


@require_http_methods(["GET", "HEAD"])
def asset(request, path):
    parts = path.split("/")
    suffix = ("." + parts[-1].rsplit(".", 1)[-1]).lower()
    if any(not part or part.startswith(".") or "\\" in part for part in parts):
        raise Http404
    public = path in PUBLIC_ASSETS or (parts[0] == "fonts" and suffix in ASSET_PREFIXES["fonts"])
    supported = (
        public
        or (len(parts) == 1 and (path in {"app.js", "components.js", "account.js", "planner.js", "planner-ui.js", "revision.js", "revision-notes.js", "data.js"} or path.endswith("-data.js")))
        or (len(parts) > 1 and parts[0] in {"papers", "notes"} and suffix in ASSET_PREFIXES[parts[0]])
    )
    if not supported:
        raise Http404
    if not public and not request.user.is_authenticated:
        return HttpResponseForbidden("Sign in to open this file.", headers={"Cache-Control": "no-store"})
    target = (settings.ASSETS / path).resolve()
    if not target.is_relative_to(settings.ASSETS) or not target.is_file():
        raise Http404
    content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    response = FileResponse(target.open("rb"), content_type=content_type)
    response["Cache-Control"] = "public, max-age=3600" if public else "private, no-store"
    if suffix == ".pdf":
        response["X-Frame-Options"] = "SAMEORIGIN"
    return response


@lru_cache(maxsize=1)
def question_ids():
    return frozenset(
        q["id"]
        for file in settings.ASSETS.glob("*data.json")
        for q in json.loads(file.read_text(encoding="utf-8"))["questions"]
    )


@never_cache
@require_http_methods(["GET", "PUT"])
def progress(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in again to access your progress."}, status=401)
    rows = Progress.objects.filter(user=request.user)
    if request.method == "GET":
        changes = [(q, b, r) for q, b, r in rows.values_list("question", "bookmark", "revised")]
        return JsonResponse({
            "bookmarks": [q for q, bookmark, _ in changes if bookmark],
            "revised": [q for q, _, revised in changes if revised],
        })
    if request.content_type != "application/json":
        return JsonResponse({"error": "Send a JSON progress update."}, status=415)
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeError):
        return JsonResponse({"error": "Invalid progress update."}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"error": "Invalid progress update."}, status=400)
    question, field, value = (data.get(key) for key in ("question", "field", "value"))
    if not isinstance(question, str) or question not in question_ids() or field not in PROGRESS_FIELDS or type(value) is not bool:
        return JsonResponse({"error": "Invalid question or progress value."}, status=400)
    item, _ = rows.get_or_create(question=question, defaults={"user": request.user})
    rows.filter(pk=item.pk).update(**{field: value})
    return JsonResponse({"value": value})


@never_cache
@require_POST
def record_study(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to study."}, status=401)
    now = timezone.now()
    User.objects.filter(pk=request.user.pk).filter(
        Q(last_study_at__isnull=True) | Q(last_study_at__lt=now - timedelta(minutes=1))
    ).update(first_study_at=Coalesce("first_study_at", now), last_study_at=now)
    return HttpResponse(status=204)


@never_cache
@login_required
@require_GET
def usage(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("This page is for the Exam Desk owner.")
    cutoff = timezone.now() - timedelta(days=30)
    totals = User.objects.filter(is_superuser=False, is_active=True).aggregate(
        registered=Count("pk"),
        studied=Count("pk", filter=Q(first_study_at__isnull=False)),
        active=Count("pk", filter=Q(last_study_at__gte=cutoff)),
    )
    return render(request, "usage.html", totals)
