import json
from datetime import timedelta
from uuid import uuid4

from django.test import Client, TestCase
from django.utils import timezone

from .models import MobileDevice, Progress, User


class MobileAccountTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.installation = str(uuid4())
        self.user = User.objects.create_user("student@example.com", "examstudy2026")

    def post(self, path, data, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        return self.client.post(path, json.dumps(data), content_type="application/json", headers=headers)

    def auth(self, action="login", **extra):
        return self.post("/api/mobile/auth/", {
            "action": action, "email": "Student@Example.com", "password": "examstudy2026",
            "installation": self.installation, **extra,
        })

    def test_registration_validation_and_account_compatibility(self):
        response = self.auth("register", email="new@example.com", password="1234567890", confirmation="1234567890")
        self.assertEqual(response.status_code, 400)
        response = self.auth("register", email="NEW@example.com", confirmation="examstudy2026")
        self.assertEqual(response.status_code, 200)
        user = User.objects.get(email="new@example.com")
        self.assertTrue(user.check_password("examstudy2026"))
        self.assertNotEqual(MobileDevice.objects.get(user=user).token_digest, response.json()["token"])
        self.assertEqual(response.json()["user"]["email"], "new@example.com")
        self.assertNotIn("password", response.json())
        self.assertEqual(self.auth("register", email="new@example.com", confirmation="examstudy2026").status_code, 400)

    def test_bearer_required_even_with_a_web_session(self):
        self.client.force_login(self.user)
        self.assertEqual(self.post("/api/mobile/sync/", {"operations": []}).status_code, 401)
        self.assertEqual(self.auth(password="wrong").status_code, 401)

    def test_retries_preserve_newer_edits(self):
        token = self.auth().json()["token"]
        batch = {"operations": [{"sequence": 1, "kind": "progress", "question": "q01", "field": "bookmark", "value": True}]}
        first = self.post("/api/mobile/sync/", batch, token)
        self.assertEqual(first.status_code, 200)
        self.assertIn("q01", first.json()["bookmarks"])
        Progress.objects.filter(user=self.user, question="q01").update(bookmark=False)
        retried = self.post("/api/mobile/sync/", batch, token)
        self.assertEqual(retried.status_code, 200)
        self.assertNotIn("q01", retried.json()["bookmarks"])
        self.assertEqual(retried.json()["acknowledged"], 1)
        self.assertEqual(Progress.objects.count(), 1)

    def test_bad_batches_do_not_apply_partial_changes(self):
        token = self.auth().json()["token"]
        one = {"sequence": 1, "kind": "progress", "question": "q01", "field": "revised", "value": True}
        gap = {**one, "sequence": 3, "question": "q02"}
        response = self.post("/api/mobile/sync/", {"operations": [one, gap]}, token)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(Progress.objects.exists())
        bad = {**one, "sequence": 2, "question": "missing"}
        response = self.post("/api/mobile/sync/", {"operations": [one, bad]}, token)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Progress.objects.exists())

    def test_delayed_study_keeps_its_original_date(self):
        token = self.auth().json()["token"]
        old = timezone.now() - timedelta(days=35)
        response = self.post("/api/mobile/sync/", {"operations": [
            {"sequence": 1, "kind": "study", "at": old.isoformat()},
            {"sequence": 2, "kind": "study", "at": (old + timedelta(hours=1)).isoformat()},
        ]}, token)
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_study_at, old)
        self.assertEqual(self.user.last_study_at, old + timedelta(hours=1))
        self.assertEqual(User.objects.filter(last_study_at__gte=timezone.now()-timedelta(days=30)).count(), 0)
        recent = timezone.now() - timedelta(minutes=1)
        self.assertEqual(self.post("/api/mobile/sync/", {"operations": [
            {"sequence": 3, "kind": "study", "at": recent.isoformat()},
        ]}, token).status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.last_study_at, recent)

    def test_revocation_expiry_and_password_change(self):
        token = self.auth().json()["token"]
        self.post("/api/mobile/sign-out/", {}, token)
        self.assertEqual(self.post("/api/mobile/sync/", {"operations": []}, token).status_code, 401)
        token = self.auth().json()["token"]
        self.user.set_password("differentstudy2026")
        self.user.save()
        self.assertEqual(self.post("/api/mobile/sync/", {"operations": []}, token).status_code, 401)
        self.user.set_password("examstudy2026")
        self.user.save()
        token = self.auth().json()["token"]
        MobileDevice.objects.update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.post("/api/mobile/sync/", {"operations": []}, token).status_code, 401)
        token = self.auth().json()["token"]
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.post("/api/mobile/sync/", {"operations": []}, token).status_code, 401)

    def test_accounts_and_installations_are_isolated(self):
        token = self.auth().json()["token"]
        self.post("/api/mobile/sync/", {"operations": [
            {"sequence": 1, "kind": "progress", "question": "q01", "field": "revised", "value": True},
        ]}, token)
        other_device = self.auth(installation=str(uuid4())).json()
        self.assertEqual(other_device["acknowledged"], 0)
        self.assertIn("q01", other_device["revised"])
        User.objects.create_user("second@example.com", "examstudy2026")
        other = self.auth(email="second@example.com").json()
        self.assertEqual(other["revised"], [])
        self.assertEqual(other["acknowledged"], 0)
        self.assertEqual(self.auth().json()["acknowledged"], 1)
        self.assertEqual(self.post("/api/mobile/sync/", {"operations": []}, token).status_code, 401)
