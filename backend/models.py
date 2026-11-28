from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **fields):
        if not email:
            raise ValueError("An email address is required.")
        user = self.model(email=email.strip().lower(), **fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password, **fields):
        fields.update(is_staff=True, is_superuser=True)
        return self.create_user(email, password, **fields)


class User(AbstractUser):
    username = None
    email = models.EmailField(unique=True)
    first_study_at = models.DateTimeField(null=True, editable=False)
    last_study_at = models.DateTimeField(null=True, db_index=True, editable=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(email=models.functions.Lower("email")),
                name="canonical_account_email",
            )
        ]


class Progress(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    question = models.CharField(max_length=100)
    bookmark = models.BooleanField(default=False)
    revised = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "question"], name="one_progress_row_per_question")
        ]


class AuthAttempt(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    expires_at = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=0)


class MobileDevice(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    installation = models.UUIDField()
    token_digest = models.CharField(max_length=64, unique=True, null=True)
    password_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    last_sequence = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "installation"], name="one_mobile_installation_per_user")
        ]


class SyncAccount(models.Model):
    """Firebase owns identity; this row owns the ordered study change stream."""
    uid = models.CharField(max_length=128, primary_key=True)
    revision = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class SyncDevice(models.Model):
    account = models.ForeignKey(SyncAccount, on_delete=models.CASCADE)
    installation = models.UUIDField()
    last_sequence = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "installation"], name="unique_sync_installation")]


class SyncOperation(models.Model):
    device = models.ForeignKey(SyncDevice, on_delete=models.CASCADE)
    sequence = models.PositiveBigIntegerField()
    digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["device", "sequence"], name="unique_sync_operation")]


class CloudProgress(models.Model):
    account = models.ForeignKey(SyncAccount, on_delete=models.CASCADE)
    question = models.CharField(max_length=100)
    bookmark = models.BooleanField(default=False)
    revised = models.BooleanField(default=False)
    revision = models.PositiveBigIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "question"], name="unique_cloud_question")]
        indexes = [models.Index(fields=["account", "revision"], name="cloud_progress_revision")]


class SavedPlan(models.Model):
    account = models.ForeignKey(SyncAccount, on_delete=models.CASCADE)
    plan_id = models.UUIDField()
    payload = models.JSONField(default=dict)
    deleted = models.BooleanField(default=False)
    revision = models.PositiveBigIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "plan_id"], name="unique_cloud_plan")]
        indexes = [models.Index(fields=["account", "revision"], name="cloud_plan_revision")]
