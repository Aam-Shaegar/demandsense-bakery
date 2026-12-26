from hashlib import sha256
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


class S3:
    def __init__(
        self,
        endpoint: str,
        bucket: str,
        region: str = "us-east-1",
        local: bool = False,
        profile: str | None = None,
    ):
        if not local and urlparse(endpoint).scheme != "https":
            raise ValueError("Для S3 требуется HTTPS")
        session = boto3.Session(profile_name=profile)
        self.client = session.client(
            "s3",
            endpoint_url=endpoint,
            region_name=region,
            config=Config(
                signature_version="s3v4",
                connect_timeout=2,
                read_timeout=5,
                retries={"total_max_attempts": 2, "mode": "standard"},
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
            ),
        )
        self.bucket = bucket

    def put(self, key: str, body: bytes) -> str:
        digest = sha256(body).hexdigest()
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                IfNoneMatch="*",
                ContentType="application/json",
                Metadata={"sha256": digest},
            )
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                raise
        self.get(key, digest)
        return digest

    def get(self, key: str, digest: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        with response["Body"] as stream:
            body = stream.read()
        if sha256(body).hexdigest() != digest:
            raise OSError("Контрольная сумма объекта не совпала")
        return body
