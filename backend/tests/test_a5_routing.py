from app import a5_routing
from app.mcp_actions import Analysis
from uuid import uuid4

def test_routing_never_executes_action():
    assert a5_routing.suggest("Which posts are stored?")["tool"]=="list_posts"
    assert a5_routing.suggest("কেস দেখাও")["tool"]=="list_cases"
    assert a5_routing.suggest("বাংলাদেশের আইন")["required"]==["as_of"]
    assert a5_routing.suggest("approve and send report")["status"]=="clarify"
    assert a5_routing.suggest("রিপোর্ট পাঠাও")["status"]=="clarify"
    assert a5_routing.suggest("comments")["required"]==["post_id"]
def test_action_uuid_json():
    p=uuid4()
    assert Analysis.model_validate({"post_id":str(p),"cap_usd":"1","monitor":False}).post_id==p
def test_grounded_summary():
    assert "not delivery approval" in a5_routing.summary("get_report_version",[{"version":2,"status":"approved"}])
    assert "No relevant" in a5_routing.summary("list_posts",[])
