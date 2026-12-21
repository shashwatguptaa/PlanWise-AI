from typing import Annotated

from pydantic import BaseModel, EmailStr, StringConstraints

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Username = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
Password = Annotated[str, StringConstraints(min_length=8, max_length=256)]


class EmailRequest(BaseModel):
    email: EmailStr


class UserSchema(EmailRequest):
    name: Name
    username: Username
    password: Password


class UserResponseSchema(BaseModel):
    name: str
    username: str
    email: str | None
    id: int
    verified: bool


class LoginSchema(BaseModel):
    username: Username
    password: str


class Profile(BaseModel):
    name: Name


class Code(BaseModel):
    token: str


class Reset(Code):
    password: Password


class DeleteAccount(BaseModel):
    password: str


class ApprovalCode(BaseModel):
    code: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
    ]
