"""Ephemeral comment identity projection for bounded inference requests.

The canonical database identifiers never leave this projection. This is identity
minimization, not anonymization of arbitrary text, screenshots or video frames.
"""
import copy,json
from uuid import UUID,uuid4

def project(body):
    b=copy.deepcopy(body);content=b["input"][1]["content"]
    data=json.loads(content if isinstance(content,str) else content[0]["text"])
    original=UUID(data["comment_id"]);version=data["content_version"]
    if type(version) is not int or version<1:raise ValueError("Invalid version")
    alias=str(uuid4())
    data["comment_id"]=alias;data["content_version"]=1
    value=json.dumps(data,ensure_ascii=False,separators=(",",":"))
    if isinstance(content,str):b["input"][1]["content"]=value
    else:content[0]["text"]=value
    def restore(output):
        if not isinstance(output,dict) or output.get("comment_id")!=alias or type(output.get("content_version")) is not int or output["content_version"]!=1:
            raise ValueError("Unexpected inference reference")
        return {**output,"comment_id":str(original),"content_version":version}
    return b,restore
