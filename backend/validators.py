from django.core.exceptions import ValidationError


class NumericPasswordValidator:
    def validate(self, password, user=None):
        if password.isnumeric():
            raise ValidationError(self.get_help_text(), code="password_entirely_numeric")

    def get_help_text(self):
        return "Your password can’t be entirely numeric."
