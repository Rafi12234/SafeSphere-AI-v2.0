from app import report_pdf


def test_pdf_renderer_is_cross_platform_and_bengali_capable():
    manifest={
        "title":"SafeSphere hackathon report",
        "case_id":"case-test",
        "report_id":"report-test",
        "version":1,
        "generated_at":"2026-12-26T10:00:00+00:00",
        "input_hash":"a"*64,
        "review_note":"Human review required.",
        "requested_action":"Human review only",
        "mode":"local",
        "focus":["human_review"],
        "as_of":"2026-12-26",
        "policy_status":"abstain_policy_disabled",
        "citations":[],
        "retention_until":"2027-01-01T00:00:00+00:00",
        "evidence":[{
            "id":"evidence-test",
            "sha256":"b"*64,
            "source_current":True,
            "manifest":{
                "provider_comment_id":"comment-1",
                "provider_post_id":"post-1",
                "content_version":1,
                "published_at":"2026-12-25T10:00:00+00:00",
                "selected_at":"2026-12-26T10:00:00+00:00",
                "source_hash":"c"*64,
                "author_display_name":"Demo commenter",
                "permalink":"https://example.invalid/comment/1",
                "text":"এই মন্তব্যটি পরীক্ষার জন্য। This is a PDF rendering test.",
                "post_caption":"Test post",
                "parent_text":"",
                "attachment_status":"none",
                "attachment":None,
                "assessment":{"payload":{
                    "primary_label":"harassment",
                    "severity":"medium",
                    "coverage":"complete",
                    "explanation":"Contains potentially abusive language.",
                    "evidence_spans":[{"quote":"এই মন্তব্যটি পরীক্ষার জন্য।"}],
                    "observations":[]
                }}
            }
        }]
    }
    report_pdf.check_font()
    raw=report_pdf.render(manifest)
    assert raw.startswith(b"%PDF-")
    assert 1000<len(raw)<=report_pdf.MAX_PDF
