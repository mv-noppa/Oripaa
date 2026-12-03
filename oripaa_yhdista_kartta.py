"""Combine the existing SVG background and vector map without changing either source."""
import argparse
import re
from copy import deepcopy
from pathlib import Path
import xml.etree.ElementTree as ET
from catalog.artwork_storage import artwork_directory

DIRECTORY = Path(__file__).resolve().parent / 'taideteoskuvat'
NS = 'http://www.w3.org/2000/svg'
INKSCAPE = 'http://www.inkscape.org/namespaces/inkscape'
ET.register_namespace('', NS)
ET.register_namespace('inkscape', INKSCAPE)
ET.register_namespace('xlink', 'http://www.w3.org/1999/xlink')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qid', required=True)
    parser.add_argument('--name', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'Q[1-9][0-9]*', args.qid):
        parser.error('--qid must be a Wikidata Q identifier')
    directory = artwork_directory(args.name, DIRECTORY)
    background = directory / f'oripaa_{args.qid}_kartta.svg'
    map_file = directory / f'oripaa_{args.qid}_karttakuva_50m.svg'
    output = directory / f'oripaa_{args.qid}_kartta_yhdistetty.svg'
    root = ET.parse(background).getroot()
    layer = next(node for node in root if node.get('id') == 'kartta')
    # The complete square map sits above the footer, with white side margins.
    map_svg = deepcopy(ET.parse(map_file).getroot())
    map_svg.set('x', '80'); map_svg.set('y', '10')
    map_svg.set('width', '840'); map_svg.set('height', '840')
    # Avoid ID collisions with the background's editable layers.
    ids = {node.get('id'): 'map_'+node.get('id') for node in map_svg.iter() if node.get('id')}
    for node in map_svg.iter():
        for key, value in list(node.attrib.items()):
            if key == 'id':
                node.set(key, ids[value])
            else:
                for old, new in ids.items():
                    value = value.replace(f'url(#{old})', f'url(#{new})')
                if value.startswith('#') and value[1:] in ids:
                    value = '#'+ids[value[1:]]
                node.set(key, value)
    layer.append(map_svg)
    for text in root.findall(f'.//{{{NS}}}text'):
        if text.text and text.text.strip() == background.name:
            text.text = output.name
    ET.ElementTree(root).write(output, encoding='utf-8', xml_declaration=True)
    print(output)


if __name__ == '__main__':
    main()
