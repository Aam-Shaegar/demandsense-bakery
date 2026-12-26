from collections.abc import Iterator

from ds.adapters.objects import S3
from ds.domain.tenancy import Network


class DisposalS3:
    def __init__(self, objects: S3):
        self.target = objects

    def files(self, prefix: str, versioned: bool) -> Iterator[dict]:
        client = self.target.client
        operation = "list_object_versions" if versioned else "list_objects_v2"
        rows = ("Versions", "DeleteMarkers") if versioned else ("Contents",)
        for page in client.get_paginator(operation).paginate(
            Bucket=self.target.bucket, Prefix=prefix
        ):
            for kind in rows:
                for record in page.get(kind, []):
                    if not record["Key"].startswith(prefix):
                        raise OSError("Объект вне разрешённого префикса")
                    args = {"Bucket": self.target.bucket, "Key": record["Key"]}
                    if versioned:
                        args["VersionId"] = record["VersionId"]
                    yield args

    def erase_network(self, network: str) -> int:
        prefix = Network(network=network).network + "/"
        client = self.target.client
        bucket = self.target.bucket
        versions = client.get_bucket_versioning(Bucket=bucket).get("Status") in {
            "Enabled",
            "Suspended",
        }
        for page in client.get_paginator("list_multipart_uploads").paginate(
            Bucket=bucket, Prefix=prefix
        ):
            for record in page.get("Uploads", []):
                if not record["Key"].startswith(prefix):
                    raise OSError("Выгрузка вне области удаления")
                client.abort_multipart_upload(
                    Bucket=bucket, Key=record["Key"], UploadId=record["UploadId"]
                )
        total = 0
        for args in self.files(prefix, versions):
            client.delete_object(**args)
            total += 1
        if next(self.files(prefix, versions), None):
            raise OSError("В хранилище остались объекты сети")
        return total
