from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator


class RegisterFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    username: str = Field(min_length=3, max_length=24)
    display_name: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=6, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        username = value.strip().removeprefix("@").lower()
        if not 3 <= len(username) <= 24 or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789_"
            for character in username
        ):
            raise ValueError(
                "Имя пользователя должно содержать 3–24 латинских символа, цифры или _."
            )
        return username

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str) -> str:
        display_name = value.strip()
        if not display_name:
            raise ValueError("Укажите отображаемое имя.")
        return display_name


class RegisterCodeRequest(RegisterFields):
    pass


class RegisterConfirm(RegisterFields):
    code: str = Field(pattern=r"^[0-9]{6}$")


class CodeRequestResponse(BaseModel):
    ok: bool = True
    message: str
    dev_code: str | None = None


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = True


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    public_id: str
    username: str
    display_name: str
    email: EmailStr
    avatar_url: str | None
    bio: str | None
    global_role: str
    created_at: datetime
    equipped_cosmetics: dict[str, dict] = Field(default_factory=dict)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserResponse


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=40)
    username: str | None = Field(default=None, min_length=3, max_length=24)
    bio: str | None = Field(default=None, max_length=500)

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Укажите отображаемое имя.")
        return normalized

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        username = value.strip().removeprefix("@").lower()
        if not 3 <= len(username) <= 24 or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789_"
            for character in username
        ):
            raise ValueError(
                "Имя пользователя должно содержать 3–24 латинских символа, цифры или _."
            )
        return username

    @model_validator(mode="after")
    def require_a_change(self) -> ProfileUpdate:
        if not self.model_fields_set:
            raise ValueError("Укажите хотя бы одно поле профиля.")
        if "display_name" in self.model_fields_set and self.display_name is None:
            raise ValueError("Отображаемое имя не может быть пустым.")
        if "username" in self.model_fields_set and self.username is None:
            raise ValueError("Имя пользователя не может быть пустым.")
        return self


class PasswordCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr | None = None

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr | None) -> str | None:
        return str(value).strip().lower() if value is not None else None


class PasswordResetConfirm(PasswordCodeRequest):
    code: str = Field(pattern=r"^[0-9]{6}$")
    new_password: str = Field(min_length=6, max_length=128)


class MessageResponse(BaseModel):
    ok: bool = True
    message: str

