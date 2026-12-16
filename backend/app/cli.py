"""Create a customer: python -m app.cli "Customer A". The API key is shown once."""
import sys

from .db import Base, SessionLocal, engine
from .models import Customer
from .security import hash_api_key, new_api_key


def create_customer(name: str) -> str:
    key = new_api_key()
    with SessionLocal() as db:
        db.add(Customer(name=name, api_key_hash=hash_api_key(key)))
        db.commit()
    return key


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit('usage: python -m app.cli "Customer name"')
    Base.metadata.create_all(engine)
    print(create_customer(sys.argv[1]))
