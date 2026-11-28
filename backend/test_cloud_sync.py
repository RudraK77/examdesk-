import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from google.auth import crypt, exceptions, jwt

from .cloud_sync import catalog
from .models import CloudProgress, SavedPlan, SyncAccount, SyncDevice, SyncOperation

PROJECT = "exam-desk-b63f0"


class SignedTokens:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Exam Desk test certificate")])
        certificate = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(cls.key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(datetime.now(timezone.utc) - timedelta(days=1)).not_valid_after(datetime.now(timezone.utc) + timedelta(days=1)).sign(cls.key, hashes.SHA256())
        cls.certificate = certificate.public_bytes(serialization.Encoding.PEM).decode()
        cls.signer = crypt.RSASigner.from_string(cls.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), key_id="test-key")

    def setUp(self):
        super().setUp()
        response = type("Response", (), {"status": 200, "data": json.dumps({"test-key": self.certificate}).encode()})()
        patcher = patch("backend.firebase_identity.certificate_request", return_value=lambda *args, **kwargs: response)
        patcher.start(); self.addCleanup(patcher.stop)
        self.installation = str(uuid4())

    def token(self, uid="student-a", **changes):
        now = int(time.time())
        claims = {"sub": uid, "aud": PROJECT, "iss": "https://securetoken.google.com/" + PROJECT,
                  "iat": now - 10, "exp": now + 3600, "auth_time": now - 10}
        claims.update(changes)
        return jwt.encode(self.signer, claims).decode()

    def send(self, operations=None, *, uid="student-a", installation=None, cursor=0, token=None, extra=None, client=None):
        body = {"installation": installation or self.installation, "cursor": cursor, "operations": operations or []}
        body.update(extra or {})
        return (client or self.client).post("/api/v1/sync/", json.dumps(body), content_type="application/json", HTTP_AUTHORIZATION="Bearer " + (token or self.token(uid)))

    def progress(self, sequence=1, value=True, field="bookmark", question="q01"):
        return {"sequence": sequence, "kind": "progress", "question": question, "field": field, "value": value}

    def plan(self):
        return {"subject": "os", "semester": "3", "exam": "CT1", "minutes": 60, "days": 1,
                "goal": "review", "percent": 40, "questionIds": ["q01", "q02"]}


@override_settings(FIREBASE_PROJECT_ID=PROJECT)
class CloudSyncTests(SignedTokens, TestCase):
    def test_health_uses_real_database(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["database"], connection.vendor)

    def test_bearer_is_required(self):
        response = self.client.post("/api/v1/sync/", "{}", content_type="application/json")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(SyncAccount.objects.exists())

    def test_signed_token_audience_issuer_expiry_and_signature(self):
        for changes in ({"aud": "another-project"}, {"iss": "https://attacker.example"}, {"exp": int(time.time()) - 10}, {"iat": int(time.time()) + 60}, {"sub": ""}):
            with self.subTest(changes=changes):
                self.assertEqual(self.send(token=self.token(**changes)).status_code, 401)
        valid = self.token()
        tampered = valid.rsplit(".", 1)[0] + "." + ("A" * 342)
        self.assertEqual(self.send(token=tampered).status_code, 401)
        self.assertEqual(self.send().status_code, 200)

    def test_certificate_network_failure_is_retryable(self):
        with patch("backend.firebase_identity.certificate_request", side_effect=exceptions.TransportError("offline")):
            self.assertEqual(self.send().status_code, 503)

    def test_sync_is_idempotent_and_changed_replay_is_rejected(self):
        operations = [self.progress(), self.progress(2, field="revised")]
        first = self.send(operations).json()
        self.assertEqual(first["acknowledged"], 2)
        self.assertEqual(first["cursor"], 2)
        self.assertEqual(self.send(operations).status_code, 200)
        self.assertEqual(SyncOperation.objects.count(), 2)
        self.assertEqual(SyncAccount.objects.get().revision, 2)
        self.assertEqual(self.send([self.progress(value=False)]).status_code, 409)
        self.assertTrue(CloudProgress.objects.get().bookmark)

    def test_sequence_gap_rejects_whole_batch(self):
        response = self.send([self.progress(), self.progress(3, field="revised")])
        self.assertEqual(response.status_code, 409)
        self.assertFalse(CloudProgress.objects.exists())
        self.assertFalse(SyncOperation.objects.exists())

    def test_large_batch_uses_bounded_queries_and_retains_each_receipt(self):
        keys = list(catalog()[0])[:50]
        operations = [self.progress(index + 1, question=key) for index, key in enumerate(keys)]
        with CaptureQueriesContext(connection) as queries:
            response = self.send(operations)
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 35)
        self.assertEqual(CloudProgress.objects.count(), 50)
        self.assertEqual(SyncOperation.objects.count(), 50)
        self.assertEqual(response.json()["acknowledged"], 50)
        operations = [self.progress(index + 51, question=key, value=False, field="revised") for index, key in enumerate(keys)]
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.send(operations).status_code, 200)
        self.assertLessEqual(len(queries), 35)
        self.assertTrue(all(row.bookmark and not row.revised for row in CloudProgress.objects.all()))

    def test_repeated_records_in_one_batch_keep_order_and_final_tombstones(self):
        plan_id = str(uuid4())
        operations = [self.progress(), self.progress(2, field="revised"), self.progress(3, value=False),
                      {"sequence": 4, "kind": "plan_save", "id": plan_id, "plan": self.plan()},
                      {"sequence": 5, "kind": "plan_delete", "id": plan_id}]
        self.assertEqual(self.send(operations).status_code, 200)
        row = CloudProgress.objects.get()
        self.assertFalse(row.bookmark); self.assertTrue(row.revised)
        self.assertEqual(row.revision, 3)
        plan = SavedPlan.objects.get()
        self.assertTrue(plan.deleted); self.assertEqual(plan.payload, {}); self.assertEqual(plan.revision, 5)
        self.assertEqual(self.send(operations).status_code, 200)
        self.assertEqual(SyncOperation.objects.count(), 5)

    def test_database_failure_rolls_back_progress_receipts_and_cursor(self):
        from django.db import IntegrityError
        self.send()
        with patch.object(SyncOperation.objects, "bulk_create", side_effect=IntegrityError("test write failure")):
            with self.assertRaises(IntegrityError):
                self.send([self.progress()])
        self.assertFalse(CloudProgress.objects.exists())
        self.assertFalse(SyncOperation.objects.exists())
        self.assertEqual(SyncAccount.objects.get().revision, 0)
        self.assertEqual(SyncDevice.objects.get().last_sequence, 0)

    def test_invalid_second_operation_does_not_apply_first(self):
        response = self.send([self.progress(), self.progress(2, question="not-in-catalog")])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CloudProgress.objects.exists())

    def test_same_installation_is_isolated_between_accounts(self):
        self.assertEqual(self.send([self.progress()]).status_code, 200)
        other = self.send(uid="student-b").json()
        self.assertEqual(other["user"], "student-b")
        self.assertEqual(other["changes"], [])
        self.assertEqual(other["acknowledged"], 0)
        self.assertEqual(SyncDevice.objects.count(), 2)
        self.assertEqual(self.send(extra={"uid": "student-b"}).status_code, 400)

    def test_other_device_receives_changes_and_false_tombstones(self):
        self.send([self.progress()])
        second = str(uuid4())
        first_pull = self.send(installation=second).json()
        self.assertTrue(first_pull["changes"][0]["bookmark"])
        self.send([self.progress(2, value=False)])
        next_pull = self.send(installation=second, cursor=first_pull["cursor"]).json()
        self.assertFalse(next_pull["changes"][0]["bookmark"])

    def test_field_changes_merge_and_later_same_field_write_wins(self):
        self.send([self.progress()])
        other = str(uuid4())
        self.send([self.progress(field="revised")], installation=other)
        row = CloudProgress.objects.get()
        self.assertTrue(row.bookmark); self.assertTrue(row.revised)
        self.send([self.progress(2, value=False)], installation=other)
        row.refresh_from_db()
        self.assertFalse(row.bookmark); self.assertTrue(row.revised)

    def test_saved_plan_roundtrip_and_delete_tombstone(self):
        plan_id = str(uuid4()); payload = self.plan()
        self.send([{"sequence": 1, "kind": "plan_save", "id": plan_id, "plan": payload}])
        self.assertEqual(SavedPlan.objects.get().payload, payload)
        self.assertEqual(self.send(installation=str(uuid4())).json()["changes"][0]["plan"], payload)
        self.send([{"sequence": 2, "kind": "plan_delete", "id": plan_id}])
        self.assertTrue(self.send(installation=str(uuid4())).json()["changes"][0]["deleted"])
        self.assertEqual(SavedPlan.objects.get().payload, {})

    def test_plan_rejects_unknown_questions_wrong_exam_and_extra_fields(self):
        for mutation in ({"questionIds": ["missing"]}, {"exam": "CT2"}, {"semester": "4"}, {"minutes": True}, {"prompt": "private text"}):
            with self.subTest(mutation=mutation):
                payload = {**self.plan(), **mutation}
                response = self.send([{"sequence": 1, "kind": "plan_save", "id": str(uuid4()), "plan": payload}])
                self.assertEqual(response.status_code, 400)
        self.assertFalse(SavedPlan.objects.exists())

    def test_delta_pages_do_not_drop_changes(self):
        account = SyncAccount.objects.create(uid="student-a", revision=251)
        ids = list(catalog()[0])[:251]
        CloudProgress.objects.bulk_create([CloudProgress(account=account, question=key, bookmark=True, revision=index + 1) for index, key in enumerate(ids)])
        page = self.send().json()
        self.assertEqual(len(page["changes"]), 250); self.assertTrue(page["hasMore"])
        next_page = self.send(cursor=page["cursor"]).json()
        self.assertEqual(len(next_page["changes"]), 1); self.assertFalse(next_page["hasMore"])
        self.assertEqual(len({row["question"] for row in page["changes"] + next_page["changes"]}), 251)

    def test_cursor_reset_rejects_upload_without_losing_history(self):
        self.send([self.progress()])
        self.assertEqual(self.send([self.progress(2)], cursor=999).status_code, 409)
        self.assertEqual(SyncAccount.objects.get().revision, 1)

    def test_limits_and_types(self):
        for operations in ([self.progress(i + 1) for i in range(51)], [{**self.progress(), "sequence": True}], [{**self.progress(), "value": 1}]):
            self.assertEqual(self.send(operations).status_code, 400)
        self.assertEqual(self.send(extra={"cursor": -1}).status_code, 400)
        self.assertEqual(self.send(extra={"installation": "not-uuid"}).status_code, 400)


@override_settings(FIREBASE_PROJECT_ID=PROJECT)
class ConcurrentCloudSyncTests(SignedTokens, TransactionTestCase):
    def test_two_device_concurrent_field_updates_are_preserved(self):
        if connection.vendor != "postgresql":
            self.skipTest("Row-lock concurrency is verified on PostgreSQL")
        token = self.token()
        def upload(field):
            close_old_connections()
            try:
                return self.send([self.progress(field=field)], installation=str(uuid4()), token=token, client=Client()).status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(list(workers.map(upload, ["bookmark", "revised"])), [200, 200])
        row = CloudProgress.objects.get()
        self.assertTrue(row.bookmark); self.assertTrue(row.revised)
        self.assertEqual(SyncAccount.objects.get().revision, 2)

    def test_concurrent_duplicate_requests_apply_once(self):
        if connection.vendor != "postgresql":
            self.skipTest("Row-lock concurrency is verified on PostgreSQL")
        token = self.token(); installation = self.installation
        def upload(_):
            close_old_connections()
            try:
                return self.send([self.progress()], installation=installation, token=token, client=Client()).status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(list(workers.map(upload, range(2))), [200, 200])
        self.assertEqual(SyncOperation.objects.count(), 1)
        self.assertEqual(SyncAccount.objects.get().revision, 1)
