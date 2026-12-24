from app.config import Settings
from app.a1_provider import configured,key_configured
from app.a1_worker import readiness

def test_env_key_alias_and_secret_redaction(monkeypatch):
    for key in ("AI_OPENAI_API_KEY","OPENAI_API_KEY","AI_A1_ENABLED","AI_A1_DATA_TRANSFER_APPROVED"):
        monkeypatch.delenv(key,raising=False)
    def settings():
        return Settings(_env_file=None,database_url="postgresql://unused",jwt_secret="x"*32)
    assert not key_configured(settings())
    monkeypatch.setenv("OPENAI_API_KEY","fixture-standard-key")
    assert key_configured(settings()) and not configured(settings())
    monkeypatch.setenv("AI_OPENAI_API_KEY","fixture-specific-key")
    monkeypatch.setenv("AI_A1_ENABLED","true")
    monkeypatch.setenv("AI_A1_DATA_TRANSFER_APPROVED","true")
    value=settings()
    assert value.ai_openai_api_key=="fixture-specific-key" and configured(value)
    assert "fixture-specific-key" not in repr(value)
    assert "ai_openai_api_key" not in value.model_dump()
    for bad in ("","YOUR_KEY","REPLACE_ME","placeholder"," a","a b"):
        monkeypatch.setenv("AI_OPENAI_API_KEY",bad)
        assert not configured(settings())

def test_preflight_fails_closed_without_leaking_errors():
    class BadDB:
        def connect(self):
            raise RuntimeError("secret database address")
    settings=Settings(_env_file=None,database_url="postgresql://unused",jwt_secret="x"*32,
        ai_openai_api_key="fixture",ai_a1_enabled=True,ai_a1_data_transfer_approved=True)
    report=readiness(BadDB(),settings)
    assert report["key_present"] and not report["schema_ready"] and not report["configured"]
    assert not report["provider_verified"] and "secret" not in str(report)
