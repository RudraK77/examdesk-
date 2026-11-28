"""Native account login and retry-safe synchronization for the offline Android edition."""
import hashlib
import json
import secrets
from datetime import timedelta
from uuid import UUID

from django.contrib.auth import authenticate
from django.db import IntegrityError, transaction
from django.db.models.functions import Coalesce, Greatest, Least
from django.http import JsonResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from .forms import RegistrationForm
from .models import MobileDevice, Progress, User
from .views import PROGRESS_FIELDS, allow_attempt, question_ids


def body_json(request):
    if request.content_type != "application/json":
        return None
    try:
        value = json.loads(request.body)
        return value if isinstance(value, dict) else None
    except (ValueError, UnicodeError):
        return None


def account_snapshot(user):
    rows = list(Progress.objects.filter(user=user).values_list("question", "bookmark", "revised"))
    return {
        "user": {"id": str(user.pk), "email": user.email},
        "bookmarks": [key for key, bookmark, _ in rows if bookmark],
        "revised": [key for key, _, revised in rows if revised],
    }


def token_digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def authorized_device(request):
    value = request.headers.get("Authorization", "")
    if not value.startswith("Bearer ") or not 32 <= len(value[7:]) <= 128:
        return None
    device = MobileDevice.objects.select_related("user").filter(
        token_digest=token_digest(value[7:]), expires_at__gt=timezone.now(), user__is_active=True,
    ).first()
    if device and constant_time_compare(device.password_hash, device.user.get_session_auth_hash()):
        return device
    return None


# These routes authenticate only the Authorization header. Browser cookies do not grant access.
@csrf_exempt
@never_cache
@sensitive_post_parameters()
@require_POST
@sensitive_variables("data", "password", "token", "result")
def authenticate_mobile(request):
    data = body_json(request)
    if data is None:
        return JsonResponse({"error": "Send a JSON sign-in request."}, status=400)
    email, password = data.get("email"), data.get("password")
    if not isinstance(email, str) or not isinstance(password, str) or len(email) > 254 or len(password) > 128:
        return JsonResponse({"error": "Enter an email address and password."}, status=400)
    email = email.strip().lower()
    try:
        installation = UUID(data.get("installation", ""))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({"error": "Invalid device identifier."}, status=400)
    action = data.get("action")
    if action not in ("login", "register"):
        return JsonResponse({"error": "Choose sign in or create account."}, status=400)
    if not allow_attempt(request, "mobile-auth", 200) or not allow_attempt(
        request, "mobile-account", 12, identity=email,
    ):
        return JsonResponse({"error": "Too many attempts. Try again in a few minutes."}, status=429)

    if action == "register":
        if not allow_attempt(request, "registration", 60):
            return JsonResponse({"error": "Too many account creations. Try again later."}, status=429)
        form = RegistrationForm({
            "email": email, "password1": password, "password2": data.get("confirmation", ""),
        })
        if not form.is_valid():
            messages = [str(message) for errors in form.errors.values() for message in errors]
            return JsonResponse({"error": " ".join(messages)}, status=400)
        try:
            with transaction.atomic():
                user = form.save()
        except IntegrityError:
            return JsonResponse({"error": "An account uses this email. Sign in to continue."}, status=400)
    else:
        user = authenticate(request, username=email, password=password)
        if user is None:
            return JsonResponse({"error": "The email or password is incorrect."}, status=401)

    # Serializing on the account prevents two first logins creating competing device records.
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user.pk)
        token = secrets.token_urlsafe(48)
        device, _ = MobileDevice.objects.get_or_create(
            user=user, installation=installation,
            defaults={"password_hash": user.get_session_auth_hash(), "expires_at": timezone.now()},
        )
        device.token_digest = token_digest(token)
        device.password_hash = user.get_session_auth_hash()
        device.expires_at = timezone.now() + timedelta(days=90)
        device.save(update_fields=["token_digest", "password_hash", "expires_at"])
        result = account_snapshot(user)
        result.update(token=token, acknowledged=device.last_sequence)
    return JsonResponse(result)


def validate_operations(operations):
    if not isinstance(operations, list) or len(operations) > 50:
        return "Send at most 50 queued changes at a time."
    previous = 0
    ids = question_ids()
    for item in operations:
        if not isinstance(item, dict) or type(item.get("sequence")) is not int:
            return "A queued change has an invalid sequence."
        sequence = item["sequence"]
        if sequence <= previous or sequence > 9007199254740991:
            return "Queued changes must be in increasing order."
        previous = sequence
        if item.get("kind") == "progress":
            if (
                not isinstance(item.get("question"), str)
                or item["question"] not in ids
                or item.get("field") not in PROGRESS_FIELDS
                or type(item.get("value")) is not bool
            ):
                return "A queued progress change is invalid."
        elif item.get("kind") == "study":
            value = item.get("at")
            if not isinstance(value, str):
                return "A study event needs its original date."
            try:
                when = parse_datetime(value)
            except ValueError:
                when = None
            if when is None or timezone.is_naive(when):
                return "A study event needs a valid date with a time zone."
        else:
            return "Unknown queued change."
    return None


@csrf_exempt
@never_cache
@require_POST
def sync(request):
    device = authorized_device(request)
    if device is None:
        return JsonResponse({"error": "Sign in again to sync. Your offline progress is saved."}, status=401)
    data = body_json(request)
    if data is None:
        return JsonResponse({"error": "Send a JSON sync request."}, status=400)
    operations = data.get("operations")
    error = validate_operations(operations)
    if error:
        return JsonResponse({"error": error}, status=400)
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=device.user_id)
        # Recheck after acquiring the lock in case logout or password change won the race.
        device = MobileDevice.objects.select_for_update().get(pk=device.pk)
        if (
            device.token_digest != token_digest(request.headers["Authorization"][7:])
            or device.expires_at <= timezone.now() or not user.is_active
            or not constant_time_compare(device.password_hash, user.get_session_auth_hash())
        ):
            return JsonResponse({"error": "Sign in again to sync. Your offline progress is saved."}, status=401)
        pending = [item for item in operations if item["sequence"] > device.last_sequence]
        if any(item["sequence"] != device.last_sequence + i + 1 for i, item in enumerate(pending)):
            return JsonResponse({"error": "A queued change is missing. Sign in again and retry."}, status=409)
        for operation in pending:
            sequence = operation["sequence"]
            if operation["kind"] == "progress":
                row, _ = Progress.objects.get_or_create(user=user, question=operation["question"])
                setattr(row, operation["field"], operation["value"])
                row.save(update_fields=[operation["field"]])
            else:
                when = min(parse_datetime(operation["at"]), timezone.now())
                User.objects.filter(pk=user.pk).update(
                    first_study_at=Least(Coalesce("first_study_at", when), when),
                    last_study_at=Greatest(Coalesce("last_study_at", when), when),
                )
            device.last_sequence = sequence
        device.expires_at = timezone.now() + timedelta(days=90)
        device.save(update_fields=["last_sequence", "expires_at"])
        result = account_snapshot(user)
        result["acknowledged"] = device.last_sequence
    return JsonResponse(result)


@csrf_exempt
@never_cache
@require_POST
def sign_out(request):
    device = authorized_device(request)
    if device:
        MobileDevice.objects.filter(pk=device.pk, token_digest=device.token_digest).update(token_digest=None)
    return JsonResponse({"signedOut": True})
