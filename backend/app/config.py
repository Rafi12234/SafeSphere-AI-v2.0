from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    safesphere_profile: Literal["advanced","hackathon"] = "advanced"
    database_url: str
    jwt_secret: str
    app_origin: str = "http://localhost:3000"
    cookie_secure: bool = False
    session_hours: int = 8
    cookie_name: str = "safesphere_session"

    # Facebook Login for Business — server-side only.
    facebook_app_id: str = ""
    facebook_app_secret: str = ""
    facebook_config_id: str = ""
    facebook_redirect_uri: str = "http://localhost:3000/api/facebook/callback"
    facebook_graph_version: str = "v27.0"
    facebook_token_encryption_key: str = ""
    security_hardening_enabled: bool = False
    auth_account_limit: int = Field(default=10,ge=1,le=100)
    auth_login_global_limit: int = Field(default=200,ge=1,le=10000)
    auth_register_global_limit: int = Field(default=30,ge=1,le=1000)
    ops_enabled: bool = False
    ops_metrics_token: str = Field(default="",repr=False,exclude=True)
    ops_queue_alert_seconds: int = Field(default=600,ge=60,le=86400)
    ops_heartbeat_stale_seconds: int = Field(default=900,ge=60,le=86400)
    billing_enabled: bool = False
    ai_delivery_enabled: bool = False
    smtp_email: str = Field(default="",repr=False,exclude=True)
    smtp_app_password: str = Field(default="",repr=False,exclude=True)
    cybercrime_email: str = Field(default="",repr=False,exclude=True)  # Personal trial Gmail only.
    ai_revisions_enabled: bool = False
    telegram_enabled: bool = False
    telegram_bot_username: str = ""
    telegram_bot_token: str = Field(default="",repr=False,exclude=True)
    telegram_webhook_secret: str = Field(default="",repr=False,exclude=True)
    ai_copilot_enabled: bool = False
    ai_a5_enabled: bool = False
    ai_a5_data_transfer_approved: bool = False
    ai_a5_model_revision: str = ""
    ai_mcp_enabled: bool = False
    ai_reports_enabled: bool = False
    ai_a4_enabled: bool = False
    ai_a4_data_transfer_approved: bool = False
    ai_a4_model_revision: str = ""
    ai_policy_enabled: bool = False
    ai_evidence_enabled: bool = False
    ai_incidents_enabled: bool = False
    ai_public_launch_enabled: bool = False
    ai_real_scheduler_enabled: bool = False
    ai_default_text_model_revision: str = ""
    ai_default_image_model_revision: str = ""
    ai_default_gif_model_revision: str = ""
    ai_default_video_model_revision: str = ""
    ai_real_runs_enabled: bool = False  # Explicit reviewed real run orchestration gate.
    ai_a2_local_signals_enabled: bool = False  # Reviewed OCR/ASR environment required.
    ai_asr_cli_path: str = "/opt/whisper/bin/whisper-cli"
    ai_asr_model_path: str = ""
    ai_asr_model_sha256: str = ""
    ai_a2_enabled: bool = False
    ai_a2_data_transfer_approved: bool = False
    ai_a2_decoder_isolation_approved: bool = False  # Reviewed deployment, not automatic sandbox.
    ai_a1_escalation_enabled: bool = False
    ai_a1_async_batch_size: int = Field(default=0,ge=0,le=100)
    ai_a1_async_batch_transfer_approved: bool = False
    ai_a1_microbatch_size: int = Field(default=1,ge=1,le=25)
    ai_a1_enabled: bool = False  # Separate explicit evaluation/activation gate.
    ai_a1_data_transfer_approved: bool = False  # Also requires scoped owner approval.
    # Local-only alternative for real Page inference without a paid API.
    ai_real_provider: Literal["openai","ollama_local","gemini_paid","gemini_free"] = "openai"
    ai_local_inference_enabled: bool = False
    ai_local_inference_isolated: bool = False
    # Unpaid Gemini defaults to authored diagnostics. Real-content trials require separate opt-in.
    gemini_free_real_content_enabled: bool = False
    gemini_free_text_only: bool = False
    gemini_free_max_requests_per_day: int = Field(default=20,ge=1,le=100000)  # Global cap across configured projects.
    gemini_free_project_min_interval_seconds: int = Field(default=4,ge=1,le=3600)
    gemini_free_max_concurrent_projects: int = Field(default=4,ge=1,le=16)
    gemini_project_ids: str = ""  # Comma-separated, same order as GEMINI_API_KEY; one distinct project ID per key.
    gemini_paid_api_key: str = Field(default="",repr=False,exclude=True)
    gemini_paid_min_interval_seconds: int = Field(default=6,ge=1,le=3600)
    gemini_paid_project_confirmed: bool = False  # Operator verifies billing and provider terms.
    gemini_demo_enabled: bool = False
    gemini_free_project_confirmed: bool = False
    gemini_api_key: str = Field(default="",repr=False,exclude=True,validation_alias=AliasChoices("GEMINI_API_KEY","GEMINI_API_KEYS"))
    gemini_model: str = ""
    gemini_expected_model_version: str = ""
    gemini_demo_rpm: int = Field(default=0,ge=0,le=1000)
    gemini_demo_rpd: int = Field(default=0,ge=0,le=100000)
    gemini_demo_tpm: int = Field(default=0,ge=0,le=10000000)
    ai_openai_api_key: str = Field(default="", repr=False, exclude=True,
        validation_alias=AliasChoices("AI_OPENAI_API_KEY", "OPENAI_API_KEY"))
    outbox_dispatch_enabled: bool = False  # Metadata-only dispatcher, never AI activation.
    media_storage_enabled: bool = False
    media_storage_provider: Literal["s3","cloudinary","local_pdf"] = "s3"
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = Field(default="",repr=False,exclude=True)
    cloudinary_api_secret: str = Field(default="",repr=False,exclude=True)
    cloudinary_erasure_approved: bool = False
    media_cleanup_enabled: bool = False  # Explicit reviewed operator cleanup only.
    media_s3_endpoint: str = ""  # Empty uses AWS default; HTTPS only except explicit local MinIO.
    media_s3_bucket: str = ""
    media_s3_region: str = "us-east-1"
    media_s3_access_key: str = ""
    media_s3_secret_key: str = ""
    media_s3_allow_local_http: bool = False
    meta_webhook_enabled: bool = False
    meta_webhook_verify_token: str = ""  # Separate random server-only verification token.
    comment_scheduler_enabled: bool = False  # Requires gateway and explicit per-post schedule.
    meta_gateway_enabled: bool = False  # Enable together on API and workers after schema/preflight.
    meta_app_min_interval_ms: int = 250  # Local policy; not Meta's published quota.
    meta_page_min_interval_ms: int = 1000
    facebook_author_enrichment_enabled: bool = False  # Controlled permitted tester lookup only.
    facebook_comment_parent_field_enabled: bool = False  # Opt-in after Graph field smoke test.
    facebook_mock: bool = False  # Enables a separately labeled fixture-only connection.
    comment_ingestion_enabled: bool = False  # Must be explicitly enabled after DB migration/privacy updates.

    model_config = SettingsConfigDict(env_file=(".env", _ENV_FILE), extra="ignore", populate_by_name=True)


def apply_profile(settings: Settings) -> Settings:
    if settings.safesphere_profile!="hackathon":
        return settings
    if settings.app_origin!="http://localhost:3000" or settings.cookie_secure or settings.facebook_redirect_uri!="http://localhost:3000/api/facebook/callback":
        raise RuntimeError("Hackathon profile is local only; use the advanced profile for deployment")
    # Reset stale advanced flags; never fabricate approvals.
    keep={"safesphere_profile","database_url","jwt_secret","facebook_app_id","facebook_app_secret",
          "facebook_config_id","facebook_token_encryption_key","facebook_graph_version",
          "cloudinary_cloud_name","cloudinary_api_key","cloudinary_api_secret","gemini_api_key",
          "gemini_project_ids","gemini_free_project_min_interval_seconds","gemini_free_max_concurrent_projects",
          "smtp_email","smtp_app_password","cybercrime_email"}
    defaults={name:field.get_default(call_default_factory=True) for name,field in Settings.model_fields.items() if name not in keep}
    paid = settings.gemini_paid_project_confirmed and settings.ai_real_provider=="gemini_paid"
    free = settings.gemini_free_real_content_enabled and settings.ai_real_provider=="gemini_free"
    text_only = settings.gemini_free_text_only
    if text_only and not (free and settings.gemini_free_project_confirmed and settings.ai_a1_data_transfer_approved):
        raise RuntimeError("Text-only trial requires gemini_free, unbilled project confirmation and reviewed transfer permission")
    free_config = {"gemini_free_real_content_enabled":True,"ai_real_provider":"gemini_free",
        "gemini_model":settings.gemini_model or "gemini-3.5-flash-lite",
        "gemini_expected_model_version":settings.gemini_expected_model_version or settings.gemini_model or "gemini-3.5-flash-lite",
        "gemini_free_max_requests_per_day":settings.gemini_free_max_requests_per_day,
        "gemini_free_project_min_interval_seconds":settings.gemini_free_project_min_interval_seconds,
        "gemini_free_max_concurrent_projects":settings.gemini_free_max_concurrent_projects,
        "gemini_paid_min_interval_seconds":max(12,settings.gemini_paid_min_interval_seconds),
        "ai_a1_data_transfer_approved":True,"ai_a2_data_transfer_approved":True,
        "ai_a2_decoder_isolation_approved":settings.ai_a2_decoder_isolation_approved} if free else {}
    paid_config = {name:getattr(settings,name) for name in ("gemini_paid_project_confirmed","gemini_paid_api_key","gemini_paid_min_interval_seconds","ai_real_provider","ai_a1_data_transfer_approved","ai_a2_data_transfer_approved","ai_a2_decoder_isolation_approved","ai_default_text_model_revision","ai_default_image_model_revision","ai_default_gif_model_revision","ai_default_video_model_revision") } if paid else {}
    profile = settings.model_copy(update={**defaults,
        "ops_enabled":bool(paid or free),
        "comment_ingestion_enabled":True,"meta_gateway_enabled":True,"outbox_dispatch_enabled":True,
        "media_storage_enabled":True,"media_storage_provider":"cloudinary","security_hardening_enabled":True,
        "gemini_demo_enabled":bool(settings.gemini_api_key.strip()),
        "gemini_model":"gemini-3.5-flash-lite","gemini_expected_model_version":"",
        "gemini_demo_rpm":1,"gemini_demo_rpd":6,"gemini_demo_tpm":34816,
        **paid_config, **free_config, **({"gemini_demo_enabled":False,"ai_a1_enabled":True,"ai_a2_enabled":True,"ai_real_runs_enabled":True,"ai_real_scheduler_enabled":True,"ai_public_launch_enabled":True,"ai_incidents_enabled":True,"ai_evidence_enabled":True,"ai_reports_enabled":True,"ai_revisions_enabled":True,"ai_delivery_enabled":True} if paid or free else {})})

    if text_only:
        return profile.model_copy(update={
            "gemini_free_text_only": True, "gemini_free_project_confirmed": True,
            "ai_a2_enabled": False, "ai_a2_data_transfer_approved": False,
            "ai_a2_decoder_isolation_approved": False,
            # Report-only local adapter. No attachment capture or outbound mail.
            "media_storage_provider": "local_pdf", "media_storage_enabled": False,
            "smtp_email": "", "smtp_app_password": "", "cybercrime_email": "",
        })
    return profile

@lru_cache
def get_settings() -> Settings:
    settings = apply_profile(Settings())
    if len(settings.jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET must be at least 32 characters")
    if not (1 <= settings.session_hours <= 24):
        raise RuntimeError("SESSION_HOURS must be between 1 and 24")
    if not (100 <= settings.meta_app_min_interval_ms <= 60000 and 100 <= settings.meta_page_min_interval_ms <= 60000):
        raise RuntimeError("Meta request intervals must be between 100 and 60000 milliseconds")
    return settings
