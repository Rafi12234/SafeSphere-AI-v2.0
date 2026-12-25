from app.config import Settings,apply_profile
from app import gemini_demo_transport as g
from app.hackathon_api import DemoRequest
from pydantic import ValidationError
import pytest


def test_hackathon_minimal_credentials_and_stale_flags():
    s=Settings(_env_file=None,database_url="postgresql+psycopg://fixture",jwt_secret="x"*32,
        safesphere_profile="hackathon",cloudinary_cloud_name="fixture",cloudinary_api_key="fixture",cloudinary_api_secret="fixture",
        gemini_api_key="A"*32,media_storage_provider="s3",ai_real_provider="ollama_local",
        ai_local_inference_enabled=True,ai_local_inference_isolated=True,ai_real_runs_enabled=True,
        ai_public_launch_enabled=True,ai_a1_enabled=True,ai_a1_data_transfer_approved=True,telegram_enabled=True,
        cloudinary_erasure_approved=True,media_cleanup_enabled=True,gemini_free_project_confirmed=True)
    p=apply_profile(s)
    assert p.comment_ingestion_enabled and p.meta_gateway_enabled and p.outbox_dispatch_enabled
    assert p.media_storage_provider=="cloudinary" and p.media_storage_enabled and p.security_hardening_enabled
    assert p.gemini_demo_enabled and p.gemini_model=="gemini-3.5-flash-lite"
    assert not g.configured(p)
    assert g.configured(p.model_copy(update={"gemini_free_project_confirmed":True}))
    assert not any((p.ai_real_runs_enabled,p.ai_public_launch_enabled,p.ai_local_inference_enabled,p.ai_local_inference_isolated,
        p.ai_a1_enabled,p.ai_a1_data_transfer_approved,p.telegram_enabled,p.cloudinary_erasure_approved,p.media_cleanup_enabled))
    assert not p.ai_default_text_model_revision
    assert p.gemini_demo_rpm==1 and p.gemini_demo_rpd==6 and p.gemini_demo_tpm==34816
    with pytest.raises(RuntimeError):apply_profile(s.model_copy(update={"app_origin":"https://example.com"}))
    assert apply_profile(s.model_copy(update={"safesphere_profile":"advanced"})).ai_real_runs_enabled


def _multimodal_settings(*,decoder=True):
    return apply_profile(Settings(_env_file=None,database_url="postgresql+psycopg://fixture",jwt_secret="x"*32,
        safesphere_profile="hackathon",ai_real_provider="gemini_free",gemini_free_real_content_enabled=True,
        gemini_api_key="A"*32,ai_a2_decoder_isolation_approved=decoder,
        smtp_email="demo.sender@gmail.com",smtp_app_password="A"*16,cybercrime_email="test.receiver@gmail.com"))


def test_hackathon_preflight_rejects_incomplete_multimodal_workers(monkeypatch):
    from app import hackathon
    s=_multimodal_settings(decoder=False)
    monkeypatch.setattr(hackathon,"get_settings",lambda:s)
    monkeypatch.setattr(hackathon,"require_facebook_setup",lambda settings:None)
    monkeypatch.setattr(hackathon,"report_storage_configured",lambda settings:True)
    with pytest.raises(SystemExit,match="Gemini real-content workers are not ready"):
        hackathon.check()


def test_hackathon_preflight_checks_pdf_renderer_for_multimodal(monkeypatch):
    from app import hackathon,real_run,report_pdf
    s=_multimodal_settings(decoder=True)
    monkeypatch.setattr(hackathon,"get_settings",lambda:s)
    monkeypatch.setattr(hackathon,"require_facebook_setup",lambda settings:None)
    monkeypatch.setattr(hackathon,"report_storage_configured",lambda settings:True)
    monkeypatch.setattr(real_run,"configured",lambda settings:True)
    def missing_font():
        raise ValueError("font missing")
    monkeypatch.setattr(report_pdf,"check_font",missing_font)
    with pytest.raises(SystemExit,match="Install reportlab\\[shaping\\]"):
        hackathon.check()


def test_demo_request_cannot_carry_real_content():
    with pytest.raises(ValidationError):DemoRequest(stage="text",confirm_unbilled_project=True,comment="real input")
    with pytest.raises(ValidationError):DemoRequest(stage="text",confirm_unbilled_project="true")
    assert DemoRequest(stage="gif",confirm_unbilled_project=True).stage=="gif"


def test_observed_version_synthetic_only():
    from test_gemini_demo import response
    raw=response()
    assert g.decode(raw,"")[0]=="gemini-receipt"
    with pytest.raises(g.Ambiguous):g.decode(raw,"gemini-other")
    raw["modelVersion"]=""
    with pytest.raises(g.Ambiguous):g.decode(raw,"")
