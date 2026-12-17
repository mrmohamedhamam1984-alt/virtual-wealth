import hashlib
import hmac
import secrets
from pathlib import Path

from .config import DATA

# ---------------------------------------------------------------------------
# Secret hashing.
#
# Two schemes coexist:
#   pbkdf2-sha256$rounds$salt$digest  — slow, for passwords (operators/users).
#   hmac-sha256$digest                — microseconds, for high-volume card CVVs.
#
# A 3-digit CVV has only 1,000 possible values, so offline brute force per card
# is trivial *regardless* of the hash cost; stretching the hash therefore buys
# nothing except throughput loss at million-card scale. The at-rest protection
# for CVVs comes instead from a server-side pepper (32 random bytes) stored in
# the data directory next to — but outside — the database, mirroring how a real
# issuer keeps card keys in a separate keystore/HSM. Losing the pepper file
# makes existing hmac-format CVVs unverifiable: back it up with the database.
# ---------------------------------------------------------------------------

_PEPPER_FILE = DATA / "card_pepper.key"
_PEPPER_CACHE = None


def _load_pepper():
    """Load (or create once) the 32-byte CVV pepper key."""
    global _PEPPER_CACHE
    if _PEPPER_CACHE is None:
        pepper = None
        try:
            if _PEPPER_FILE.exists():
                data = _PEPPER_FILE.read_bytes()
                if len(data) == 32:
                    pepper = data
        except OSError:
            pepper = None
        if pepper is None:
            pepper = secrets.token_bytes(32)
            try:
                DATA.mkdir(exist_ok=True)
                _PEPPER_FILE.write_bytes(pepper)
                _PEPPER_FILE.chmod(0o600)
            except OSError:
                pass  # read-only filesystem: fall back to a per-process pepper
        _PEPPER_CACHE = pepper
    return _PEPPER_CACHE


def hash_secret(value, rounds=120_000):
    """Slow password hash (PBKDF2) — never use per-card at bulk scale."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", str(value).encode("utf-8"), salt, rounds)
    return "pbkdf2-sha256$%d$%s$%s" % (rounds, salt.hex(), digest.hex())


def hash_secret_fast(value):
    """Fast keyed hash for card CVVs: one HMAC-SHA256 (~1µs) instead of
    PBKDF2's ~50-100ms. Same at-rest guarantee for a 3-digit secret because
    the search space is 1,000 either way; the pepper lives outside the DB."""
    mac = hmac.new(_load_pepper(), str(value).encode("utf-8"), hashlib.sha256).hexdigest()
    return "hmac-sha256$" + mac


def verify_secret(value, encoded):
    encoded = str(encoded or "")
    if encoded.startswith("hmac-sha256$"):
        try:
            expected = bytes.fromhex(encoded[len("hmac-sha256$"):])
        except ValueError:
            return False
        actual = hmac.new(_load_pepper(), str(value).encode("utf-8"), hashlib.sha256).digest()
        return hmac.compare_digest(actual, expected)
    try:
        algorithm, rounds_text, salt_hex, digest_hex = encoded.split("$", 3)
        rounds = int(rounds_text)
        if algorithm != "pbkdf2-sha256" or not 10_000 <= rounds <= 2_000_000:
            return False
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac(
            "sha256", str(value).encode("utf-8"), bytes.fromhex(salt_hex), rounds
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)
