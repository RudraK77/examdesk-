import json
import re
from datetime import timedelta

from django.contrib.auth import SESSION_KEY
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forms import RegistrationForm
from .models import AuthAttempt, Progress, User

PASSWORD = "An old atlas of three yellow rivers."
MINIMUM_PASSWORD = "R7k-P4n!2q"


def submit(client, name, data):
    route = reverse(name)
    page = client.get(route)
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode())[1]
    return client.post(route, {**data, "csrfmiddlewaretoken": token})


def update_progress(client, question="q01", field="bookmark", value=True):
    return client.put(
        reverse("progress"),
        json.dumps({"question": question, "field": field, "value": value}),
        content_type="application/json",
        headers={"X-CSRFToken": client.cookies["csrftoken"].value},
    )


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AccountTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def test_files_and_library_require_sign_in(self):
        self.assertRedirects(self.client.get("/"), "/sign-in/?next=/")
        paths = [
            "/data.js", "/chem-data.js", "/app.js", "/planner.js", "/planner-ui.js",
            "/revision.js", "/revision-notes.js", "/papers/co/sem1-09.jpg",
        ]
        for route in paths:
            self.assertEqual(self.client.get(route).status_code, 403, route)
            self.assertEqual(self.client.head(route).status_code, 403, route)
        self.assertEqual(self.client.get("/data.json").status_code, 404)
        self.assertEqual(self.client.get("/revision-notes.json").status_code, 404)
        self.assertEqual(self.client.get("/assets/index.html").status_code, 404)
        self.assertEqual(self.client.get("/style.css").status_code, 200)
        self.assertEqual(self.client.get("/api/progress/").status_code, 401)

    def test_signup_duplicate_sign_out_and_sign_back_in(self):
        credentials = {"email": "Student@Example.com", "password1": MINIMUM_PASSWORD, "password2": MINIMUM_PASSWORD}
        self.assertEqual(self.client.post(reverse("register"), credentials).status_code, 403)
        short = MINIMUM_PASSWORD[:-1]
        response = submit(self.client, "register", {**credentials, "password1": short, "password2": short})
        self.assertFormError(response.context["form"], "password2",
                             "This password is too short. It must contain at least 10 characters.")
        numeric = "1234567890"
        response = submit(self.client, "register", {**credentials, "password1": numeric, "password2": numeric})
        self.assertFormError(response.context["form"], "password2",
                             "Your password can’t be entirely numeric.")
        self.assertFalse(User.objects.exists())
        self.assertRedirects(submit(self.client, "register", credentials), "/")
        user = User.objects.get(email="student@example.com")
        self.assertNotEqual(user.password, MINIMUM_PASSWORD)
        self.assertTrue(user.check_password(MINIMUM_PASSWORD))
        signed_in = self.client.get("/")
        self.assertContains(signed_in, 'data-hosted="true"')
        self.assertIn("no-store", signed_in["Cache-Control"])
        self.assertTrue(self.client.cookies["examdesk_session"]["httponly"])
        for route in ("/data.js", "/revision.js", "/revision-notes.js"):
            content = self.client.get(route)
            self.assertEqual(content.status_code, 200)
            self.assertIn("no-store", content["Cache-Control"])
            # Close the asset handles without emitting request_finished inside
            # TestCase's transaction (GZip can replace file_to_stream).
            for closer in content._resource_closers:
                self.addCleanup(closer)
        self.assertEqual(self.client.get("/sign-out/").status_code, 405)
        self.assertEqual(self.client.post("/sign-out/").status_code, 403)
        self.client.post("/sign-out/", {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value})
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.client.get("/data.js").status_code, 403)
        duplicate = submit(self.client, "register", {**credentials, "email": "STUDENT@example.com"})
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(User.objects.count(), 1)
        login = submit(self.client, "sign-in", {
            "username": "STUDENT@EXAMPLE.COM", "password": MINIMUM_PASSWORD, "next": "https://example.net/",
        })
        self.assertRedirects(login, "/")

    def test_registration_accepts_common_and_email_based_passwords_without_a_checklist(self):
        self.assertNotContains(self.client.get(reverse("register")), 'class="helptext"')
        for email, password in (
            ("student@example.com", "password123"),
            ("studentname@example.com", "studentname"),
        ):
            with self.subTest(email=email):
                form = RegistrationForm({"email": email, "password1": password, "password2": password})
                self.assertTrue(form.is_valid(), form.errors)

    def test_rate_limit(self):
        form = {"username": "student@example.com", "password": "wrong"}
        for _ in range(12):
            self.assertEqual(submit(self.client, "sign-in", form).status_code, 200)
        blocked = submit(self.client, "sign-in", form)
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked["Retry-After"]), 0)
        self.assertTrue(AuthAttempt.objects.filter(count=12).exists())

    def test_password_reset_is_single_use_and_revokes_old_session(self):
        user = User.objects.create_user("student@example.com", PASSWORD)
        old_browser = Client()
        old_browser.force_login(user)
        reset = submit(self.client, "password_reset", {"email": "STUDENT@example.com"})
        self.assertRedirects(reset, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        reset_path = re.search(r"http://testserver(/password-reset/\S+/)", mail.outbox[0].body)[1]
        form = self.client.get(reset_path, follow=True)
        clean_path = form.redirect_chain[-1][0]
        self.assertNotContains(form, 'class="helptext"')
        token = self.client.cookies["csrftoken"].value
        response = self.client.post(clean_path, {
            "new_password1": MINIMUM_PASSWORD,
            "new_password2": MINIMUM_PASSWORD,
            "csrfmiddlewaretoken": token,
        })
        self.assertRedirects(response, reverse("password_reset_complete"))
        user.refresh_from_db()
        self.assertTrue(user.check_password(MINIMUM_PASSWORD))
        self.assertEqual(old_browser.get("/data.js").status_code, 403)
        self.assertContains(self.client.get(reset_path), "expired or was already used")

    def test_progress_persists_independently_per_account(self):
        a = User.objects.create_user("a@example.com", PASSWORD)
        b = User.objects.create_user("b@example.com", PASSWORD)
        self.client.force_login(a)
        self.client.get("/")
        self.assertEqual(self.client.put("/api/progress/", {}, content_type="application/json").status_code, 403)
        self.assertEqual(update_progress(self.client, question="invalid").status_code, 400)
        self.assertEqual(update_progress(self.client, field="user").status_code, 400)
        self.assertEqual(update_progress(self.client).status_code, 200)
        self.assertEqual(update_progress(self.client, field="revised").status_code, 200)
        self.assertEqual(update_progress(self.client, value=False).status_code, 200)
        self.assertEqual(update_progress(self.client, value=False).status_code, 200)
        another = Client()
        another.force_login(a)
        self.assertEqual(another.get("/api/progress/").json(), {"bookmarks": [], "revised": ["q01"]})
        another.force_login(b)
        self.assertEqual(another.get("/api/progress/").json(), {"bookmarks": [], "revised": []})
        self.assertEqual(Progress.objects.filter(user=a, question="q01").count(), 1)

    def test_owner_counts_distinct_students_and_recent_activity(self):
        owner = User.objects.create_superuser("owner@example.com", PASSWORD)
        student = User.objects.create_user("student@example.com", PASSWORD)
        old = User.objects.create_user("old@example.com", PASSWORD)
        User.objects.create_user("unused@example.com", PASSWORD)
        User.objects.create_user("disabled@example.com", PASSWORD, is_active=False)
        old_time = timezone.now() - timedelta(days=31)
        User.objects.filter(pk=old.pk).update(first_study_at=old_time, last_study_at=old_time)
        self.client.force_login(student)
        self.client.get("/")
        self.assertEqual(self.client.get(reverse("usage")).status_code, 403)
        self.assertEqual(self.client.post(reverse("record-study")).status_code, 403)
        token = self.client.cookies["csrftoken"].value
        for _ in range(2):
            self.assertEqual(self.client.post(reverse("record-study"), headers={"X-CSRFToken": token}).status_code, 204)
        self.client.force_login(owner)
        report = self.client.get(reverse("usage"))
        self.assertEqual(report.status_code, 200)
        self.assertEqual([report.context[key] for key in ("registered", "studied", "active")], [3, 2, 1])
