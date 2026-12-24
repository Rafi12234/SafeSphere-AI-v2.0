from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import pytest
from benchmarks.ai_throughput import scenario,run

def test_million_cost_scenario_exact_no_default_price():
    # Artificial prices for arithmetic testing, not vendor prices.
    rates={kind:{"rates":{"input_tokens":"0.000001","cached_input_tokens":"0","output_tokens":"0.000002"},
        "markup_eligible":True} for kind in ("text","image","gif","video")}
    value=scenario(rates)
    assert sum(value["counts"].values())==1000000
    assert Decimal(value["total_usd"])==sum(Decimal(x["total_usd"]) for x in value["by_stage"].values())
    assert value["kind"].startswith("scenario_using_synthetic")
    with pytest.raises(KeyError):
        scenario({})

@pytest.mark.skipif(sys.platform!="linux" or not Path("/usr/bin/ffmpeg").is_file(),reason="Linux FFmpeg fixture")
def test_offline_full_page_adapter_benchmark(tmp_path):
    path=tmp_path/"fixture.mp4"
    subprocess.run(["/usr/bin/ffmpeg","-v","error","-f","lavfi","-i","color=c=blue:s=64x64:r=8",
        "-t","3","-c:v","libx264","-threads","1",str(path)],check=True,timeout=20)
    report=run(path.read_bytes(),pages=1,workers=2,delay_ms=0)
    assert report["kind"]=="offline_mock_http_and_local_decoder"
    assert report["requests"]==100 and report["partial"]>=1
    assert len(report["pages"])==1 and sum(x["requests"] for x in report["pages"][0]["pools"].values())==100
    assert report["members_per_second"]>0
    print("AI_THROUGHPUT_FIXTURE",report)
