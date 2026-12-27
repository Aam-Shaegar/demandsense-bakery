from secrets import token_hex


def write(folder, name, data):
    path = folder / name
    with path.open("x", encoding="utf-8") as file:
        file.write(data + "\n")
    path.chmod(0o444)


def storage_files(folder, bucket):
    for name in ("owner", "app", "forecast", "training"):
        user = "postgres" if name == "owner" else "bakery_" + name
        password = token_hex(32)
        write(
            folder, name, f"host=db dbname=bakery user={user} password={password} sslmode=disable"
        )
        if name == "owner":
            write(folder, "owner_password", password)
    storage, secret = token_hex(12), token_hex(32)
    write(
        folder,
        "storage.env",
        f"S3_BUCKET={bucket}\nAWS_ACCESS_KEY_ID={storage}\nAWS_SECRET_ACCESS_KEY={secret}",
    )
    write(folder, "aws", f"[default]\naws_access_key_id={storage}\naws_secret_access_key={secret}")
