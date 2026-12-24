"""SS-019 exact media/context identity and model visual observation contract."""
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,model_validator
from sqlalchemy.orm import Session
from .ai_results import StageOutput,digest,_identity
from .ai_text import load_text_input,TextInput
from .ai_media_input import load_source,MediaSource,prepare_media_source
from .ai_media_decode import decode,Derivation,DECODER_VERSION
from .media_storage import StorageError
from .ai_media_signals import Signals,extract
from .processing_queue import _lock_task

def context_key(source,context):
    return digest([str(source.asset_id),str(source.occurrence_id),source.sha,source.size,source.mime,
        source.kind,context.input_hash,context.context_hash])

def current_media_context(db,task,*,lock=False,completion=False):
    source=load_source(db,task,lock=lock,completion=completion)
    context=load_text_input(db,task,lock=lock,allow_empty=True) if source else None
    return context_key(source,context) if context is not None else None

@dataclass(frozen=True)
class PreparedMedia:
    source:MediaSource
    context:TextInput
    derivation:Derivation
    signals:Signals|None=None

    @property
    def context_hash(self):
        return context_key(self.source,self.context)

    @property
    def input_hash(self):
        return digest([self.derivation.input_hash,self.signals.key]) if self.signals is not None else self.derivation.input_hash

    @property
    def partial(self):
        # Independent extraction does not make sampled video exhaustive.
        missing=(self.signals.ocr_status!="processed" or self.signals.asr_status not in ("not_applicable","absent","transcribed")) if self.signals is not None else self.derivation.audio_status not in ("not_applicable","absent")
        return (self.derivation.coverage!="complete" or missing
            or self.context.text_truncated or self.context.context_truncated or self.context.parent_missing)

    def manifest(self):
        result={"source_sha256":self.source.sha,"decoder_version":DECODER_VERSION,
            "duration_ms":self.derivation.duration_ms,"coverage":self.derivation.coverage,
            "reason":self.derivation.reason,"audio_status":self.derivation.audio_status,
            "timestamp_kind":"nominal_sampling" if self.source.kind=="video" else "decoded_frame",
            "frames":[{"index":f.index,"timestamp_ms":f.timestamp_ms,"sha256":f.sha256_hex} for f in self.derivation.frames],
            "ocr_method":"model_visual_reading_unverified","asr_status":"not_performed"}
        if self.signals is not None:
            result.update(self.signals.manifest())
        return result

def prepare_media_stage(engine,settings,task_id,owner,**kwargs):
    with prepare_media_source(engine,settings,task_id,owner,**kwargs) as (source,stream):
        derivation=decode(source,stream)
    signals=extract(derivation,settings) if settings.ai_a2_local_signals_enabled else None
    with Session(engine) as db:
        task=_lock_task(db,task_id,owner)
        if not task or load_source(db,task,lock=True)!=source:
            return None
        context=load_text_input(db,task,lock=True,allow_empty=True)
        if context is None:
            return None
        prepared=PreparedMedia(source,context,derivation,signals)
        identity=_identity(db,task,prepared.input_hash,prepared.context_hash)
        return (identity,prepared) if identity else None

class VisualObservation(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    frame_index:int=Field(ge=0,lt=64)
    observation:str=Field(min_length=1,max_length=600)
    visible_text:str=Field(max_length=1000)

class MediaStageOutput(StageOutput):
    stage:Literal["image","gif","video"]
    observations:list[VisualObservation]=Field(max_length=16)
    uncertainty:Literal["low","medium","high"]

    @model_validator(mode="after")
    def review_observations(self):
        if self.uncertainty=="high" and not self.requires_review:
            raise ValueError("High uncertainty needs review")
        if self.primary_label not in ("safe","uncertain") and not self.observations:
            raise ValueError("Harmful visual result needs frame observation")
        if len({o.frame_index for o in self.observations})!=len(self.observations):
            raise ValueError("Duplicate frame observation")
        return self

def validate_media_output(output,prepared):
    frames=prepared.derivation.frames
    if prepared.derivation.source_sha!=prepared.source.sha or not 1<=len(frames)<=16:
        raise ValueError("Invalid derivation")
    if any(sha256(f.jpeg).hexdigest()!=f.sha256_hex for f in frames):
        raise ValueError("Derived frame changed")
    if output.stage!=prepared.source.kind:
        raise ValueError("Mismatched modality")
    if prepared.partial and (output.coverage!="partial" or not output.requires_review):
        raise ValueError("Partial input requires partial coverage and review")
    if not {o.frame_index for o in output.observations}<={f.index for f in frames}:
        raise ValueError("Observation references unknown frame")
    return output
