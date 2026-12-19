"""
API anahtarı yönetimi (komut satırı).

Kullanım (docker compose ile):
    docker compose run --rm api python manage_keys.py create --owner ali --name laptop
    docker compose run --rm api python manage_keys.py list [--owner ali]
    docker compose run --rm api python manage_keys.py revoke <key-id>

Anahtarın kendisi yalnızca `create` sırasında bir kez gösterilir; veritabanında
sadece özeti saklanır, sonradan geri okunamaz.
"""
import argparse
import sys
import uuid

from database import SessionLocal
from models import ApiKey
from security import generate_api_key, hash_api_key


def create_key(db, owner: str, name: str | None) -> tuple[ApiKey, str]:
    plain = generate_api_key()
    record = ApiKey(id=str(uuid.uuid4()), key_hash=hash_api_key(plain), owner=owner, name=name)
    db.add(record)
    db.commit()
    return record, plain


def list_keys(db, owner: str | None):
    query = db.query(ApiKey).order_by(ApiKey.created_at)
    if owner:
        query = query.filter(ApiKey.owner == owner)
    return query.all()


def revoke_key(db, key_id: str) -> bool:
    record = db.query(ApiKey).filter(ApiKey.id == key_id).first()
    if record is None:
        return False
    record.revoked = True
    db.commit()
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="API anahtarı yönetimi")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="Yeni anahtar üret")
    p_create.add_argument("--owner", required=True, help="Anahtarın sahibi (kullanıcı adı)")
    p_create.add_argument("--name", help="Anahtar için etiket (örn. laptop)")

    p_list = sub.add_parser("list", help="Anahtarları listele")
    p_list.add_argument("--owner", help="Sadece bu kullanıcının anahtarları")

    p_revoke = sub.add_parser("revoke", help="Anahtarı iptal et")
    p_revoke.add_argument("key_id")

    args = parser.parse_args(argv)

    db = SessionLocal()
    try:
        if args.command == "create":
            record, plain = create_key(db, args.owner, args.name)
            print(f"Anahtar oluşturuldu (id: {record.id}, sahip: {record.owner}).")
            print("Bu anahtar bir daha gösterilmeyecek, şimdi kaydedin:\n")
            print(plain)
        elif args.command == "list":
            for k in list_keys(db, args.owner):
                durum = "İPTAL" if k.revoked else "aktif"
                print(f"{k.id}  {k.owner:<15} {k.name or '-':<15} {durum:<6} {k.created_at}")
        elif args.command == "revoke":
            if not revoke_key(db, args.key_id):
                print("Anahtar bulunamadı.", file=sys.stderr)
                return 1
            print("Anahtar iptal edildi.")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
