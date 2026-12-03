"""Create a Oripää artwork vector map from Wikimedia zoom-17 SVG tiles."""
import argparse
import json
import math
import re
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import requests
from catalog.artwork_storage import artwork_directory

ZOOM, SIZE = 17, 600
SVG = 'http://www.w3.org/2000/svg'
XLINK = 'http://www.w3.org/1999/xlink'
ET.register_namespace('', SVG)
ET.register_namespace('xlink', XLINK)

def element(tag, attributes=None, text=None):
    node = ET.Element(f'{{{SVG}}}{tag}', attributes or {})
    node.text = text
    return node

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qid', required=True)
    parser.add_argument('--latitude', type=float, required=True)
    parser.add_argument('--longitude', type=float, required=True)
    parser.add_argument('--name', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'Q[1-9][0-9]*', args.qid):
        parser.error('--qid must be a Wikidata Q identifier')
    if not (-85 <= args.latitude <= 85 and -180 <= args.longitude <= 180):
        parser.error('Coordinates outside the supported map area')
    QID, LATITUDE, LONGITUDE = args.qid, args.latitude, args.longitude
    world = 256 * 2**ZOOM
    cx = (LONGITUDE + 180) / 360 * world
    cy = (1 - math.asinh(math.tan(math.radians(LATITUDE))) / math.pi) / 2 * world
    left, top = cx - SIZE / 2, cy - SIZE / 2
    root = element('svg', {'width': '10cm', 'height': '10cm', 'viewBox': f'0 0 {SIZE} {SIZE}'})
    root.append(element('title', text=f'Teoksen kartta; {args.name}'))
    root.append(element('metadata', text=json.dumps({
        'wikidata': f'https://www.wikidata.org/wiki/{QID}', 'P625': [LATITUDE, LONGITUDE],
        'zoom': ZOOM, 'scale_bar_metres': 50, 'created': date.today().isoformat(),
        'map': 'Wikimedia Maps, osm-intl', 'data': '© OpenStreetMap contributors, ODbL',
        'copyright': 'https://www.openstreetmap.org/copyright',
    }, ensure_ascii=False)))
    defs = element('defs')
    clip = element('clipPath', {'id': 'map-boundary'})
    clip.append(element('rect', {'width': str(SIZE), 'height': str(SIZE)}))
    defs.append(clip)
    root.append(defs)
    tiles = element('g', {'id': 'kartta', 'clip-path': 'url(#map-boundary)'})
    headers = {'User-Agent': 'publicArtBot/1.0 (https://fi.wikipedia.org/wiki/User:Aurorakiitäjä)'}
    with requests.Session() as session:
        for ty in range(math.floor(top/256), math.floor((top+SIZE)/256)+1):
            for tx in range(math.floor(left/256), math.floor((left+SIZE)/256)+1):
                url = f'https://maps.wikimedia.org/osm-intl/{ZOOM}/{tx}/{ty}.svg?lang=fi'
                response = session.get(url, headers=headers, timeout=30)
                response.raise_for_status()
                tile = ET.fromstring(response.content)
                prefix = f't{tx}_{ty}_'
                ids = {node.attrib['id']: prefix+node.attrib['id'] for node in tile.iter() if 'id' in node.attrib}
                for node in tile.iter():
                    for key, value in list(node.attrib.items()):
                        if key == 'id':
                            node.set(key, ids[value])
                        else:
                            value = re.sub(r'url\(#([^)]*)\)', lambda m: f'url(#{ids.get(m[1], m[1])})', value)
                            if value.startswith('#') and value[1:] in ids:
                                value = '#'+ids[value[1:]]
                            node.set(key, value)
                tile.set('x', str(tx*256-left)); tile.set('y', str(ty*256-top))
                tile.set('width','256'); tile.set('height','256')
                tiles.append(tile)
    root.append(tiles)
    marker = element('g', {'id': 'teos', 'transform': 'translate(300 300)'})
    marker.append(element('path', {'d': 'M 0 0 C -4 -6 -13 -16 -13 -25 A 13 13 0 1 1 13 -25 C 13 -16 4 -6 0 0 Z', 'fill': '#0866c6', 'stroke': 'white', 'stroke-width':'2'}))
    marker.append(element('circle', {'cx':'0','cy':'-25','r':'4','fill':'white'}))
    root.append(marker)
    footer = element('g', {'id':'mittakaava-ja-lahde', 'font-family':'Arial, sans-serif', 'font-size':'9'})
    footer.append(element('rect', {'x':'0','y':'574','width':'600','height':'26','fill':'white','fill-opacity':'.9'}))
    metres_per_pixel = math.cos(math.radians(LATITUDE))*2*math.pi*6378137/world
    bar = 50/metres_per_pixel
    footer.append(element('path', {'d':f'M 12 580 V 586 H {12+bar} V 580','stroke':'black','fill':'none'}))
    footer.append(element('text', {'x':'12','y':'597'}, '50 m'))
    link=element('a', {'href':'https://www.openstreetmap.org/copyright'})
    link.append(element('text', {'x':'590','y':'593','text-anchor':'end'}, 'Wikimedia Maps | © OpenStreetMap contributors'))
    footer.append(link); root.append(footer)
    output=artwork_directory(args.name, Path(__file__).resolve().parent/'taideteoskuvat')/f'oripaa_{QID}_karttakuva_50m.svg'
    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(output,encoding='utf-8',xml_declaration=True)
    print(output)

if __name__ == '__main__':
    main()
