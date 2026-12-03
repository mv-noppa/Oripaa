from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

import requests
from django.conf import settings

from wikipedia_tables_to_json import PUBLIC_ART_USER_AGENT

from .artwork_storage import artwork_directory


ARTWORK_IMAGE_DIR = settings.BASE_DIR / "taideteoskuvat"
MIN_IMAGE_BYTES = 300_000
MAX_IMAGE_BYTES = 15_000_000
ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/png"}


class ArtworkImageError(RuntimeError):
    pass


def original_wikimedia_image_url(image_url: str) -> str:
    """Return the upload.wikimedia.org URL behind a parsed thumbnail URL."""
    parsed = urlsplit(image_url)
    if parsed.scheme != "https" or parsed.hostname not in {
        "thumb.wikimedia.org",
        "upload.wikimedia.org",
    }:
        raise ArtworkImageError("Kuva ei ole Wikimedia-palvelimella.")

    parts = parsed.path.split("/")
    if "thumb" in parts:
        thumb_index = parts.index("thumb")
        if len(parts) <= thumb_index + 4:
            raise ArtworkImageError("Wikimedia-esikatselukuvan URL on virheellinen.")
        parts = parts[:thumb_index] + parts[thumb_index + 1 : -1]

    suffix = Path(parts[-1]).suffix.casefold()
    if suffix not in {".jpg", ".jpeg", ".png"}:
        raise ArtworkImageError("Kuva ei ole JPEG- tai PNG-muodossa.")
    return urlunsplit(("https", "upload.wikimedia.org", "/".join(parts), "", ""))


def _image_extension(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    raise ArtworkImageError("Ladattu tiedosto ei ole kelvollinen JPEG- tai PNG-kuva.")


def original_wikimedia_image_filename(image_url: str) -> str:
    original_url = original_wikimedia_image_url(image_url)
    encoded_name = urlsplit(original_url).path.rsplit("/", 1)[-1]
    name = "".join(
        "_" if character in "/\\" or ord(character) < 32 else character
        for character in unquote(encoded_name)
    ).strip()
    if not name or name in {".", ".."}:
        raise ArtworkImageError("Wikimedia-kuvan tiedostonimi on virheellinen.")
    return name


def stored_artwork_image(item: Any) -> Path | None:
    if not item.image_url:
        return None
    try:
        filename = original_wikimedia_image_filename(item.image_url)
        candidate = artwork_directory(item, ARTWORK_IMAGE_DIR) / filename
    except ArtworkImageError:
        return None
    if candidate.is_file():
        return candidate
    legacy = ARTWORK_IMAGE_DIR / filename
    return legacy if legacy.is_file() else None


def download_original_artwork_image(item: Any) -> Path:
    existing = stored_artwork_image(item)
    if existing:
        target = artwork_directory(item, ARTWORK_IMAGE_DIR) / existing.name
        if existing != target:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(existing, target)
            except OSError as error:
                raise ArtworkImageError(f"Kuvan tallennus epäonnistui: {error}") from error
        return target
    if not item.image_url:
        raise ArtworkImageError("Wikipedia-luettelossa ei ole teoskuvaa.")

    source_url = original_wikimedia_image_url(item.image_url)
    filename = original_wikimedia_image_filename(source_url)
    try:
        response = requests.get(
            source_url,
            headers={"User-Agent": PUBLIC_ART_USER_AGENT},
            stream=True,
            timeout=(5, 30),
            allow_redirects=True,
        )
    except requests.RequestException as error:
        raise ArtworkImageError(f"Kuvan lataus epäonnistui: {error}") from error
    try:
        response.raise_for_status()
        final_url = original_wikimedia_image_url(response.url)
        if final_url != source_url:
            raise ArtworkImageError("Kuvan lataus ohjautui odottamattomaan osoitteeseen.")
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].casefold()
        if content_type not in ALLOWED_CONTENT_TYPES:
            raise ArtworkImageError("Wikimedia ei palauttanut JPEG- tai PNG-kuvaa.")
        try:
            content_length = int(response.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = 0
        if content_length and not MIN_IMAGE_BYTES <= content_length <= MAX_IMAGE_BYTES:
            raise ArtworkImageError("Kuvan koko ei ole sallitulla välillä.")

        chunks = []
        size = 0
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            size += len(chunk)
            if size > MAX_IMAGE_BYTES:
                raise ArtworkImageError("Kuva on suurempi kuin 15 MB.")
            chunks.append(chunk)
        if size < MIN_IMAGE_BYTES:
            raise ArtworkImageError("Kuva on pienempi kuin 0,3 MB.")
        data = b"".join(chunks)
        extension = _image_extension(data)
        expected_extension = Path(filename).suffix.casefold()
        if (expected_extension == ".png") != (extension == ".png"):
            raise ArtworkImageError("Kuvan sisältö ei vastaa sen tiedostopäätettä.")
    except requests.RequestException as error:
        raise ArtworkImageError(f"Kuvan lataus epäonnistui: {error}") from error
    finally:
        response.close()

    try:
        directory = artwork_directory(item, ARTWORK_IMAGE_DIR)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / filename
        temporary = target.with_name(f"{target.name}.tmp")
        temporary.write_bytes(data)
        temporary.replace(target)
    except OSError as error:
        raise ArtworkImageError(f"Kuvan tallennus epäonnistui: {error}") from error
    return target
