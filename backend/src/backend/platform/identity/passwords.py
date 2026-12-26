from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

MIN_PASSWORD_LENGTH = 12
# Scrambling a huge text would keep the server busy, so we set a limit.
MAX_PASSWORD_LENGTH = 128

# Argon2 is a one-way scrambler: it turns a password into a "hash", and nobody
# can turn the hash back into the password. It is slow on purpose, so that
# someone who steals the database cannot try millions of guesses per second.
hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """Return the scrambled form that is safe to store."""
    # Argon2 mixes in random data each time, so two people with the same
    # password still get two different hashes.
    return hasher.hash(password)


def is_password_correct(password: str, password_hash: str) -> bool:
    """Scramble the typed password the same way and compare the results."""
    try:
        return hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False
