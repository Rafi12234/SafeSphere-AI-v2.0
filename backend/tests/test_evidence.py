from app.evidence import permalink

def test_permalink_removes_tokens_and_refuses_other_origins():
    assert permalink("https://www.facebook.com/story.php?id=123&access_token=secret&comment_id=4#x")=="https://www.facebook.com/story.php?id=123&comment_id=4"
    assert permalink("https://www.facebook.com.evil.example/path") is None
    assert permalink("https://user@facebook.com/path") is None
