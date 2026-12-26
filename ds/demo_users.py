from hashlib import sha256

STORES = (("s7", "Пекарня на Лесной"), ("s8", "У парка"), ("s9", "На набережной"))


def identities():
    return [
        dict(
            network="training",
            stores=tuple(s[0] for s in STORES),
            actor="operator",
            roles=("director", "technologist", "admin", "manager", "lead", "baker"),
            credential_digest=sha256(b"bakery-training").hexdigest(),
        ),
        dict(
            network="training",
            stores=("s7",),
            actor="baker",
            roles=("baker",),
            credential_digest=sha256(b"baker-training").hexdigest(),
        ),
    ]
