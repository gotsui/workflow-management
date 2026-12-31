from django.contrib.auth.models import AbstractUser
from django.core.validators import RegexValidator
from django.db import models

employee_id_validator = RegexValidator(
    regex=r"^[a-z_][a-z0-9_-]{0,31}$",
    message="従業員IDは先頭が半角小文字の英字またはアンダースコアで、半角小文字の英数字・ハイフン・アンダースコア（32文字以内）で入力してください。",
)


class User(AbstractUser):
    username = models.CharField(
        "従業員ID",
        max_length=32,
        unique=True,
        validators=[employee_id_validator],
    )

    class Meta:
        db_table = "accounts_user"
        verbose_name = "ユーザー"
        verbose_name_plural = "ユーザー"
