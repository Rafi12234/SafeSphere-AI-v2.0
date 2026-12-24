"""Private, content-addressed S3-compatible media storage. Never issue public ACLs.

Deployment must verify the bucket is private, encrypted, and access/retention
policies are appropriate. The adapter never creates a bucket or changes ACLs.
"""
import base64
import hashlib
import re
from urllib.parse import urlsplit
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


class StorageError(Exception):
    pass


CLOUD_PREFIX=re.compile(r"cloudinary/[0-9a-f]{32}/")

def provider(settings):
    return getattr(settings,"media_storage_provider","s3")

def cloud_configured(settings):
    return bool(settings.media_storage_enabled
        and re.fullmatch(r"[A-Za-z0-9_-]{1,100}",getattr(settings,"cloudinary_cloud_name",""))
        and re.fullmatch(r"[A-Za-z0-9_-]{1,128}",getattr(settings,"cloudinary_api_key",""))
        and re.fullmatch(r"[A-Za-z0-9_-]{1,256}",getattr(settings,"cloudinary_api_secret","")))

def storage_namespace(settings):
    if provider(settings)=="s3":return ""
    if provider(settings)=="local_pdf" and report_storage_configured(settings):
        return "local_pdf/"
    if provider(settings)=="cloudinary" and cloud_configured(settings):
        return "cloudinary/"+hashlib.sha256(settings.cloudinary_cloud_name.encode()).hexdigest()[:32]+"/"
    raise StorageError("Private media storage is not configured")

def storage_key(settings,key):
    return storage_namespace(settings)+key

def logical_key(key):
    if not isinstance(key,str):return None
    if key.startswith("local_pdf/"):
        return key[len("local_pdf/"):]
    match=CLOUD_PREFIX.match(key)
    return key[match.end():] if match else key

def key_matches_provider(settings,key):
    try:
        logical=logical_key(key)
        return logical is not None and key==storage_key(settings,logical)
    except StorageError:return False

def report_storage_configured(settings):
    if provider(settings) == "local_pdf":
        from .local_pdf import configured
        return configured(settings)
    return storage_configured(settings)


def storage_configured(settings):
    if provider(settings)=="cloudinary":return cloud_configured(settings)
    if provider(settings)!="s3":return False
    if not (settings.media_storage_enabled and settings.media_s3_access_key and settings.media_s3_secret_key
            and re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",settings.media_s3_bucket)):
        return False
    endpoint=settings.media_s3_endpoint
    if not endpoint:
        return True
    try:
        url=urlsplit(endpoint)
        return bool(url.hostname and not url.username and not url.password and not url.query and not url.fragment
            and url.path in ("","/") and (url.scheme=="https" or (url.scheme=="http"
            and settings.media_s3_allow_local_http and url.hostname in ("localhost","127.0.0.1","::1"))))
    except ValueError:
        return False


def object_key(workspace,connection,sha,asset_id=None):
    if not re.fullmatch(r"[0-9a-f]{64}",sha):
        raise ValueError("Invalid content hash")
    prefix=f"workspaces/{workspace}/connections/{connection}/media/{sha}"
    # Historical keys remain readable. Every new generation has a UUID
    # suffix; a retired key can never be reused by another capture.
    return prefix if asset_id is None else f"{prefix}/{UUID(str(asset_id))}"


def valid_object_key(key,workspace,connection,sha,asset_id):
    try:
        return logical_key(key) in (object_key(workspace,connection,sha),
                       object_key(workspace,connection,sha,asset_id))
    except (TypeError,ValueError):
        return False


class PrivateStorage:
    # Compatibility factory: all existing callers retain the same contract.
    def __new__(cls,settings=None):
        if cls is PrivateStorage and settings is not None and provider(settings)=="local_pdf":
            from .local_pdf import LocalPDF
            return LocalPDF(settings)
        if cls is PrivateStorage and settings is not None and provider(settings)=="cloudinary":
            from .cloudinary_storage import CloudinaryStorage
            return CloudinaryStorage(settings)
        return super().__new__(cls)

    def __init__(self,settings):
        if not storage_configured(settings):
            raise StorageError("Private media storage is not configured")
        self.bucket=settings.media_s3_bucket
        try:
            self.client=boto3.client("s3",endpoint_url=settings.media_s3_endpoint or None,
                region_name=settings.media_s3_region,aws_access_key_id=settings.media_s3_access_key,
                aws_secret_access_key=settings.media_s3_secret_key,
                config=Config(signature_version="s3v4",connect_timeout=5,read_timeout=20,
                    retries={"total_max_attempts":2,"mode":"standard"},s3={"addressing_style":"path"}))
        except (BotoCoreError,ValueError):
            raise StorageError("Private storage configuration unavailable") from None

    @staticmethod
    def _s3_key(key):
        if not isinstance(key,str) or key.startswith(('cloudinary/', 'local_pdf/')):
            raise StorageError('Storage provider mismatch')

    def _head(self,key):
        self._s3_key(key)
        try:
            return self.client.head_object(Bucket=self.bucket,Key=key)
        except ClientError as exc:
            if exc.response.get("Error",{}).get("Code") in ("404","NoSuchKey","NotFound"):
                return None
            raise StorageError("Private storage metadata unavailable") from None
        except BotoCoreError:
            raise StorageError("Private storage metadata unavailable") from None

    @staticmethod
    def _matches(head,sha,size,mime):
        return bool(head and head.get("ContentLength")==size and head.get("ContentType")==mime
                    and head.get("Metadata",{}).get("sha256")==sha)

    def put_verified(self,key,source,sha,size,mime):
        # Use an immutable content-addressed key. Existing matching object may be
        # reused after a crash; an unexpected object is never overwritten.
        head=self._head(key)
        if head is None:
            try:
                source.seek(0)
                md5=hashlib.md5(usedforsecurity=False)
                while chunk:=source.read(65536):
                    md5.update(chunk)
                source.seek(0)
                self.client.put_object(Bucket=self.bucket,Key=key,Body=source,ContentLength=size,
                    ContentType=mime,Metadata={"sha256":sha},ContentMD5=base64.b64encode(md5.digest()).decode(),
                    IfNoneMatch="*")
            except ClientError as exc:
                if exc.response.get("Error",{}).get("Code") not in ("412","PreconditionFailed","ConditionalRequestConflict"):
                    raise StorageError("Private media upload failed") from None
            except BotoCoreError:
                raise StorageError("Private media upload failed") from None
            head=self._head(key)
        if not self._matches(head,sha,size,mime):
            raise StorageError("Stored object integrity metadata mismatch")


    def delete_verified(self,key,sha,size,mime):
        """Erase one retired generation, never a mismatched or versioned object.

        Versioned or suspended buckets require a separate approved all-version
        erasure protocol. Do not treat a delete marker as physical deletion.
        """
        self._s3_key(key)
        try:
            versioning=self.client.get_bucket_versioning(Bucket=self.bucket)
            if versioning.get("Status") is not None or versioning.get("MFADelete") is not None:
                raise StorageError("Versioned storage requires operator review")
            head=self._head(key)
            if head is None:
                return
            if (not self._matches(head,sha,size,mime) or not head.get("ETag")
                    or head.get("VersionId") not in (None,"null")
                    or head.get("ObjectLockMode") is not None
                    or head.get("ObjectLockLegalHoldStatus")=="ON"):
                raise StorageError("Stored object requires operator review")
            self.client.delete_object(Bucket=self.bucket,Key=key,IfMatch=head["ETag"])
            if self._head(key) is not None:
                raise StorageError("Object absence could not be verified")
        except (ClientError,BotoCoreError):
            raise StorageError("Private media deletion unavailable") from None

    def open_verified(self,key,sha,size,mime,selection=None):
        self._s3_key(key)
        params={"Bucket":self.bucket,"Key":key}
        if selection is not None:
            start,end=selection
            params["Range"]=f"bytes={start}-{end}"
        try:
            result=self.client.get_object(**params)
        except (ClientError,BotoCoreError):
            raise StorageError("Private media read failed") from None
        body=result.get("Body")
        expected=size if selection is None else end-start+1
        expected_range=None if selection is None else f"bytes {start}-{end}/{size}"
        expected_status=200 if selection is None else 206
        if (body is None or result.get("ContentLength")!=expected or result.get("ContentType")!=mime
            or result.get("Metadata",{}).get("sha256")!=sha
            or result.get("ContentRange")!=expected_range
            or result.get("ResponseMetadata",{}).get("HTTPStatusCode")!=expected_status
            or result.get("ContentEncoding") not in (None,"identity")):
            if body is not None:
                body.close()
            raise StorageError("Private media response metadata mismatch")
        return body
