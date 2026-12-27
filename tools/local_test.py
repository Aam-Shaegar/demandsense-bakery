import os
import subprocess
import sys
import time
from contextlib import contextmanager
from secrets import token_hex

import boto3
from botocore.exceptions import BotoCoreError, ClientError


@contextmanager
def temporary_store():
    if os.getenv("DS_S3_ENDPOINT"):
        yield os.environ.copy()
        return
    name = "demandsense-test-" + token_hex(6)
    env = os.environ | {
        "S3_BUCKET": name,
        "AWS_ACCESS_KEY_ID": token_hex(12),
        "AWS_SECRET_ACCESS_KEY": token_hex(32),
    }
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "-p",
            "127.0.0.1::8333",
            "-e",
            "S3_BUCKET",
            "-e",
            "AWS_ACCESS_KEY_ID",
            "-e",
            "AWS_SECRET_ACCESS_KEY",
            "chrislusf/seaweedfs:4.48@sha256:4e61d15fd35994cb1e43e1e553dff106794841fd9a99ade2fc8c8bfce4d7872d",
            "mini",
            "-dir=/data",
        ],
        env=env,
        check=True,
    )
    try:
        address = subprocess.check_output(["docker", "port", name, "8333/tcp"], text=True).strip()
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("Требуется локальный закрытый бакет")
        endpoint = "http://" + address
        store = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name="us-east-1",
            aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
        )
        for _ in range(25):
            try:
                store.head_bucket(Bucket=name)
                break
            except BotoCoreError, ClientError:
                time.sleep(0.5)
        else:
            raise RuntimeError("Не готово хранилище тестов")
        yield env | {"DS_S3_ENDPOINT": endpoint}
    finally:
        subprocess.run(["docker", "stop", "-t", "5", name], check=True)


if __name__ == "__main__":
    with temporary_store() as settings:
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *sys.argv[1:]],
            env=settings | {"DS_BROWSER": "1"},
            check=True,
        )
