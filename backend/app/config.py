import base64

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: SecretStr
    credential_encryption_key: SecretStr
    n8n_webhook_url: str
    n8n_webhook_jwt_secret: SecretStr
    internal_service_token: SecretStr
    analysis_timeout_seconds: int = 900
    delivery_timeout_seconds: int = 120
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587

    @field_validator("credential_encryption_key")
    @classmethod
    def key_is_32_bytes(cls, value: SecretStr) -> SecretStr:
        if len(base64.b64decode(value.get_secret_value())) != 32:
            raise ValueError("must be 32 bytes, base64 encoded")
        return value


settings = Settings()
