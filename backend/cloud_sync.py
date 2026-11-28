"""Authenticated, ordered and retry-safe sync for the Firebase Android app."""
import hashlib
import json
from functools import lru_cache
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from .firebase_identity import VerificationUnavailable, firebase_uid
from .models import CloudProgress, SavedPlan, SyncAccount, SyncDevice, SyncOperation
from .views import allow_attempt

MAX_INTEGER = 9007199254740991
PAGE_SIZE = 250
SEMESTERS = {
    "m1": "1", "chem": "1", "pps": "1", "iks": "1", "civil": "1",
    "m2": "2", "physics": "2", "mechanical": "2", "electronics": "2", "co": "2", "communication": "2", "graphics": "2",
    "os": "3", "ds": "3", "m3": "3", "psychology": "3", "german": "3",
    "dms": "4", "techcom": "4", "env": "4", "sociology": "4", "personality": "4", "disaster": "4", "dbms": "4", "java": "4", "automation": "4",
    "accounting": "5", "dmdw": "5", "flats": "5", "se": "5", "daa": "5",
    "acv": "6", "compiler": "6", "nlp": "6", "networks": "6", "vision": "6", "bi": "6",
}


@lru_cache(maxsize=1)
def catalog():
    questions, subjects = {}, set()
    for path in settings.ASSETS.glob("*data.json"):
        subject = path.name.removesuffix("-data.json") if path.name != "data.json" else "os"
        data = json.loads(path.read_text())
        subjects.add(subject)
        papers = {paper["id"]: paper for paper in data["papers"]}
        for question in data["questions"]:
            paper = papers[question["paper"]]
            eligible = not data.get("questionsOnly") and not question.get("pending") and bool(question["answers"])
            questions[question["id"]] = (subject, paper["type"], str(paper.get("semester", SEMESTERS[subject])), eligible)
    return questions, subjects


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def uuid(value):
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def validate_plan(plan):
    if not isinstance(plan, dict) or set(plan) != {"subject", "semester", "exam", "minutes", "days", "goal", "percent", "questionIds"}:
        return False
    questions, subjects = catalog()
    if plan["subject"] not in subjects or plan["semester"] not in ("1", "2", "3", "4", "5", "6"):
        return False
    if plan["exam"] not in ("CT1", "CT2", "End Semester") or plan["goal"] not in ("review", "score", "pass"):
        return False
    if not integer(plan["minutes"], 5, 10080) or not integer(plan["days"], 1, 7) or plan["minutes"] < 5 * plan["days"] or not integer(plan["percent"], 1, 99):
        return False
    ids = plan["questionIds"]
    return isinstance(ids, list) and 1 <= len(ids) <= 20 and all(isinstance(key, str) and questions.get(key) == (plan["subject"], plan["exam"], plan["semester"], True) for key in ids) and len(set(ids)) == len(ids)


def validate_operations(operations):
    if not isinstance(operations, list) or len(operations) > 50:
        return False
    previous = 0
    questions, _ = catalog()
    for item in operations:
        if not isinstance(item, dict) or not integer(item.get("sequence"), previous + 1, MAX_INTEGER):
            return False
        previous = item["sequence"]
        kind = item.get("kind")
        if kind == "progress":
            if set(item) != {"sequence", "kind", "question", "field", "value"} or not isinstance(item["question"], str) or item["question"] not in questions or item["field"] not in ("bookmark", "revised") or type(item["value"]) is not bool:
                return False
        elif kind in ("plan_save", "plan_delete"):
            expected = {"sequence", "kind", "id", "plan"} if kind == "plan_save" else {"sequence", "kind", "id"}
            if set(item) != expected or uuid(item["id"]) is None or kind == "plan_save" and not validate_plan(item["plan"]):
                return False
        else:
            return False
    return True


def operation_digest(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def changes(account, cursor):
    rows = [{"kind": "progress", "question": row.question, "bookmark": row.bookmark, "revised": row.revised, "revision": row.revision}
            for row in CloudProgress.objects.filter(account=account, revision__gt=cursor).order_by("revision")[:PAGE_SIZE + 1]]
    rows += [{"kind": "plan", "id": str(row.plan_id), "plan": row.payload, "deleted": row.deleted, "revision": row.revision}
             for row in SavedPlan.objects.filter(account=account, revision__gt=cursor).order_by("revision")[:PAGE_SIZE + 1]]
    rows.sort(key=lambda item: item["revision"])
    has_more = len(rows) > PAGE_SIZE
    page = rows[:PAGE_SIZE]
    return {"changes": page, "hasMore": has_more, "cursor": page[-1]["revision"] if has_more else account.revision}


@never_cache
@require_GET
def health(request):
    try:
        SyncAccount.objects.exists()
    except DatabaseError:
        return JsonResponse({"status": "unavailable", "service": "examdesk-sync"}, status=503)
    return JsonResponse({"status": "ok", "service": "examdesk-sync", "protocol": 1, "database": connection.vendor})


@csrf_exempt
@never_cache
@require_POST
@sensitive_variables("uid", "data")
def sync(request):
    try:
        uid = firebase_uid(request)
    except VerificationUnavailable:
        return JsonResponse({"error": "Sign-in verification is temporarily unavailable. Your progress stays on the phone."}, status=503)
    if uid is None:
        return JsonResponse({"error": "Sign in again to sync. Your progress stays on the phone."}, status=401)
    if not allow_attempt(request, "firebase-sync", 600, period=300, identity=uid):
        response = JsonResponse({"error": "Please wait before syncing again."}, status=429)
        response["Retry-After"] = "300"
        return response
    try:
        if request.content_type != "application/json" or len(request.body) > 262144:
            raise ValueError
        data = json.loads(request.body)
        if not isinstance(data, dict) or set(data) != {"installation", "cursor", "operations"}:
            raise ValueError
        installation = uuid(data["installation"])
        if installation is None or not integer(data["cursor"], 0, MAX_INTEGER) or not validate_operations(data["operations"]):
            raise ValueError
    except (ValueError, TypeError):
        return JsonResponse({"error": "This sync request is invalid. No study changes were applied."}, status=400)

    # All devices of one account share this lock. Separate accounts sync independently.
    with transaction.atomic():
        SyncAccount.objects.get_or_create(uid=uid)
        account = SyncAccount.objects.select_for_update().get(uid=uid)
        if data["cursor"] > account.revision:
            return JsonResponse({"error": "The server history changed. Keep your local progress and contact the app owner."}, status=409)
        device, _ = SyncDevice.objects.get_or_create(account=account, installation=installation)
        receipts = dict(SyncOperation.objects.filter(device=device, sequence__in=[item["sequence"] for item in data["operations"]]).values_list("sequence", "digest"))
        for item in data["operations"]:
            if item["sequence"] <= device.last_sequence and receipts.get(item["sequence"]) != operation_digest(item):
                return JsonResponse({"error": "A queued operation conflicts with its earlier upload. Keep your local progress."}, status=409)
        pending = [item for item in data["operations"] if item["sequence"] > device.last_sequence]
        if any(item["sequence"] != device.last_sequence + index + 1 for index, item in enumerate(pending)):
            return JsonResponse({"error": "A queued operation is missing. Keep your local progress and retry."}, status=409)
        # The account lock protects the whole batch. Load each record once and
        # persist its final state together, retaining a receipt for every edit.
        question_ids = {item["question"] for item in pending if item["kind"] == "progress"}
        plan_ids = {uuid(item["id"]) for item in pending if item["kind"] != "progress"}
        progress_rows = {row.question: row for row in CloudProgress.objects.filter(account=account, question__in=question_ids)}
        plan_rows = {row.plan_id: row for row in SavedPlan.objects.filter(account=account, plan_id__in=plan_ids)}
        new_receipts = []
        for item in pending:
            account.revision += 1
            if item["kind"] == "progress":
                row = progress_rows.get(item["question"])
                if row is None:
                    row = progress_rows[item["question"]] = CloudProgress(account=account, question=item["question"])
                setattr(row, item["field"], item["value"])
                row.revision = account.revision
            else:
                plan_id = uuid(item["id"])
                row = plan_rows.get(plan_id)
                if row is None:
                    row = plan_rows[plan_id] = SavedPlan(account=account, plan_id=plan_id)
                row.deleted = item["kind"] == "plan_delete"
                row.payload = {} if row.deleted else item["plan"]
                row.revision = account.revision
            new_receipts.append(SyncOperation(device=device, sequence=item["sequence"], digest=operation_digest(item)))
            device.last_sequence = item["sequence"]
        for model, rows, fields in ((CloudProgress, progress_rows.values(), ["bookmark", "revised", "revision"]),
                                    (SavedPlan, plan_rows.values(), ["deleted", "payload", "revision"])):
            existing = [row for row in rows if row.pk is not None]
            model.objects.bulk_create([row for row in rows if row.pk is None])
            model.objects.bulk_update(existing, fields)
        SyncOperation.objects.bulk_create(new_receipts)
        device.save(update_fields=["last_sequence"])
        if pending:
            account.save(update_fields=["revision", "updated_at"])
        response = {"protocol": 1, "user": uid, "acknowledged": device.last_sequence, **changes(account, data["cursor"])}
    return JsonResponse(response)
