from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )
    
    # Database
    database_url: str
    
    # JWT
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expiration_hours: int = 24
    
    # Stripe
    stripe_secret_key: str
    stripe_publishable_key: str
    stripe_webhook_secret: str
    
    # Amazon SES
    aws_region: str = "us-east-1"
    aws_access_key_id: Optional[str] = None
    aws_secret_access_key: Optional[str] = None
    ses_from_email: str
    ses_from_name: Optional[str] = "Beyond Flowers by Zendora"
    
    # Third-Party Auth
    third_party_auth_url: Optional[str] = None
    third_party_auth_token: Optional[str] = None

    # Foveo sync (disabled when the shared secret is unset)
    foveo_sync_secret: Optional[str] = None
    foveo_placeholder_email_domains: list[str] = ["foveo.org"]
    # Zendora → Foveo collection lifecycle callbacks. Both URL and secret must be set.
    foveo_api_base_url: Optional[str] = None
    foveo_collection_events_path: str = "/v1/str/zendora/collections/events/"
    foveo_http_timeout_seconds: float = 10.0

    # Google Geocoding (used only by Celery workers for Foveo addresses)
    google_geocoding_api_key: Optional[str] = None
    google_geocoding_default_country: str = "CA"
    google_geocoding_timeout_seconds: float = 10.0
    
    # Frontend
    frontend_url: str = "https://localhost:3000"
    
    # Redis & Celery
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: Optional[str] = None
    celery_result_backend: Optional[str] = None
    
    # Admin Panel
    admin_username: str = "admin"
    admin_password: str = "changeme"
    
    # Local image uploads
    upload_dir: str = "uploads"
    max_upload_bytes: int = 5_242_880

    # Environment
    environment: str = "development"
    
    # CORS
    cors_origins: list[str] = ["*"]
    
    @property
    def get_celery_broker_url(self) -> str:
        """Get Celery broker URL, defaults to redis_url if not set."""
        return self.celery_broker_url or self.redis_url
    
    @property
    def get_celery_result_backend(self) -> str:
        """Get Celery result backend URL, defaults to redis_url if not set."""
        return self.celery_result_backend or self.redis_url
    
    @property
    def is_production(self) -> bool:
        return self.environment == "production"


# Global settings instance
settings = Settings()
