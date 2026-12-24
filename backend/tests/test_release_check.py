from datetime import datetime,timezone,timedelta
from hashlib import sha256
from app import release_check
def test_release_bundle_never_authorizes_and_public_distinct(tmp_path):
    now=datetime.now(timezone.utc);commit="a"*40
    artifact=tmp_path/"fixture.txt";artifact.write_text("synthetic evidence")
    item={"status":"reviewed_pass","reviewer_role":"fixture reviewer","reviewed_at":now.isoformat(),
          "commit":commit,"artifact":"fixture.txt","sha256":sha256(artifact.read_bytes()).hexdigest()}
    data={"schema":"ss-release-evidence-v1","channel":"private","commit":commit,"gates":{x:dict(item) for x in release_check.PRIVATE}}
    result=release_check.validate(data,tmp_path,"private",commit,now=now)
    assert result["bundle_consistent"] and not result["release_authorized"]
    public=release_check.validate({**data,"channel":"public"},tmp_path,"public",commit,now=now)
    assert "meta_app_review:missing_review" in public["issues"] and not public["bundle_consistent"]
    data["gates"]["paid_model_eval"]["reviewed_at"]=(now-timedelta(days=31)).isoformat()
    data["gates"]["telegram_live"]["artifact"]="../outside"
    result=release_check.validate(data,tmp_path,"private",commit,now=now)
    assert "paid_model_eval:invalid_review_date" in result["issues"]
    assert "telegram_live:artifact_mismatch" in result["issues"]
    assert release_check.validate(data,tmp_path,"private","b"*40,now=now)["issues"]
