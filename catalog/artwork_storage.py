"""Shared naming for each artwork's notes and images."""
import hashlib
from pathlib import Path


def safe_artwork_name(value: str) -> str:
    cleaned = "".join(
        "_" if character in "/\\:" or ord(character) < 32 else character
        for character in value.strip()
    )
    cleaned = " ".join(cleaned.split()).strip(" .") or "nimeton_teos"
    if len(cleaned.encode("utf-8")) > 180:
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:10]
        cleaned = cleaned.encode("utf-8")[:165].decode("utf-8", errors="ignore") + "_" + digest
    return cleaned


def artwork_directory(item, root: Path) -> Path:
    name = item if isinstance(item, str) else item.name
    return root / safe_artwork_name(name)
