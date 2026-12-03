from html import escape
from pathlib import Path
from textwrap import wrap

from django.conf import settings

from .artwork_storage import artwork_directory


def _map_path(item, filename: str) -> Path:
    root = settings.BASE_DIR / "taideteoskuvat"
    target = artwork_directory(item, root) / filename
    legacy = root / filename
    return target if target.is_file() or not legacy.is_file() else legacy


def artwork_map_path(item) -> Path:
    identifier = item.wikidata_qid or str(item.local_identifier)
    return _map_path(item, f"oripaa_{identifier}_kartta.svg")


def artwork_detail_map_path(item) -> Path:
    identifier = item.wikidata_qid or str(item.local_identifier)
    return _map_path(item, f"oripaa_{identifier}_karttakuva_50m.svg")


def artwork_combined_map_path(item, image_format="svg") -> Path:
    if image_format not in {"svg", "png"}:
        raise ValueError("Tuntematon karttakuvan muoto.")
    identifier = item.wikidata_qid or str(item.local_identifier)
    return _map_path(item, f"oripaa_{identifier}_kartta_yhdistetty.{image_format}")


def ensure_artwork_map(item) -> Path:
    """Create an editable SVG once; preserve all later manual edits."""
    path = artwork_map_path(item)
    if path.is_file():
        target = artwork_directory(item, settings.BASE_DIR / "taideteoskuvat") / path.name
        if path != target:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                output.write(path.read_bytes())
        return target
    title = f"Teoksen kartta; {item.name}"
    lines = wrap(title, width=48) or [title]
    first_y = 920 - (len(lines) - 1) * 38
    title_text = "\n".join(
        f'      <tspan x="40" y="{first_y + index * 38}">{escape(line)}</tspan>'
        for index, line in enumerate(lines)
    )
    svg = f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="10cm" height="10cm" viewBox="0 0 1000 1000">
  <title>{escape(title)}</title>
  <g id="pohja" inkscape:groupmode="layer" inkscape:label="Valkoinen pohja">
    <rect width="1000" height="1000" fill="white"/>
  </g>
  <g id="kartta" inkscape:groupmode="layer" inkscape:label="Karttakuva">
    <!-- Lisää karttakuva tähän; alareuna on varattu teksteille. -->
  </g>
  <g id="tekstit" inkscape:groupmode="layer" inkscape:label="Teoksen nimi ja tiedostonimi"
     fill="black" font-family="Arial, sans-serif">
    <text font-size="32">
{title_text}
    </text>
    <text x="40" y="965" font-size="22">{escape(path.name)}</text>
  </g>
</svg>
'''
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as output:
            output.write(svg)
    except FileExistsError:
        pass
    return path
