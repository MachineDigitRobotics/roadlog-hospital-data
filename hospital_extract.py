"""Hospital points from an OpenStreetMap extract (issue #62, backend/docs/hospital-data.md).

Standard library only: the daily workflow (.github/workflows/hospital-data.yml) runs it on a
GitHub runner without Django, and the backend imports its rules (kinds, the India box, the
manifest) so that the file it writes and the loader (manage.py load_hospital_data) agree.

    osmium tags-filter india.osm.pbf nwr/amenity=hospital,clinic nwr/healthcare=hospital,clinic \\
        -f osm -o filtered.osm
    python3 hospital_extract.py --input filtered.osm --out out/ --source-date 2026-12-05T21:22:02Z \\
        --source-url https://download.geofabrik.de/asia/india/india-261205.osm.pbf --source-md5 <md5>

The input is the OSM XML that `osmium tags-filter` writes: the matching nodes, ways and
relations, and the nodes and member ways they reference (osmium adds those by default). Each
place becomes one point: a node as it is, a way or a relation at the centre of the bounding box
of its nodes (of its member nodes and member ways for a relation). That is the centre Overpass
gives with `out center`, so the database and the Overpass providers agree. Relations that are
not multipolygons (for example type=site) are kept too; `osmium export` would drop them.

Kept, as the Overpass query of issue #95 asks: amenity=hospital or healthcare=hospital, and
amenity=clinic or healthcare=clinic only with emergency=yes. Places outside a loose box around
India, without a point, or of any other kind are dropped and counted in the manifest.

Writes hospitals-YYYYMMDD.jsonl.gz (one JSON object per line, sorted by type and id, gzip with
no time stamp so the same input gives the same bytes) and hospitals-latest.json, the manifest.
"""

import argparse
import datetime
import gzip
import hashlib
import json
import math
import os
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET

SCHEMA = 'roadlog-hospitals/1'
GENERATOR = 'roadlog hospital_extract 1'
ATTRIBUTION = '\u00a9 OpenStreetMap contributors'
LICENCE = 'ODbL 1.0'
LICENCE_URL = 'https://opendatacommons.org/licenses/odbl/1-0/'
COPYRIGHT_URL = 'https://www.openstreetmap.org/copyright'
MANIFEST_NAME = 'hospitals-latest.json'
DATA_NAME_RE = re.compile(r'^hospitals-(\d{8})\.jsonl\.gz$')

KIND_HOSPITAL = 'hospital'
KIND_CLINIC = 'clinic'
KINDS = (KIND_HOSPITAL, KIND_CLINIC)
OSM_TYPES = ('node', 'way', 'relation')
# A loose box around India (mainland, the Andaman and Nicobar Islands, Lakshadweep), in
# degrees: south, north, west, east. Geofabrik's India extract reaches a little past the
# border; places in Nepal, Bangladesh or Bhutan inside the box are kept (a hospital across the
# border can still be the nearest).
INDIA_BOX = (6.0, 37.6, 68.0, 97.5)
TEXT_MAX_LENGTH = 200
ADDRESS_MAX_LENGTH = 500
TAG_MAX_LENGTH = 64
# The rows have 7 decimals of a degree, the precision of OpenStreetMap itself.
COORDINATE_DECIMALS = 7
SOURCE_DATE_FORMAT = '%Y-%m-%dT%H:%M:%SZ'
# The row count a real India file must have, checked by the workflow (--check-row-count) and by
# manage.py load_hospital_data (backend/docs/hospital-data.md, "Thresholds"). The India file of
# 5 Dec 2026 had ROW_COUNT_MEASURED rows; the floor and the ceiling are far from it on purpose,
# to stop a broken or wrong extract (a single State, an empty filter, a different country),
# not normal day to day changes.
ROW_COUNT_MEASURED = 56299
ROW_FLOOR = 30000
ROW_CEILING = 200000
ROW_KEYS = ('type', 'id', 'lat', 'lon', 'kind', 'name', 'amenity', 'healthcare', 'emergency', 'phone', 'address')


def text(value, limit: int = TEXT_MAX_LENGTH) -> str | None:
    """A tag value as one line (white space folded, control characters dropped), at most
    `limit` characters, or None. Format characters stay: the zero width joiner and non-joiner
    are part of the spelling in Indic scripts (seen in names and addresses of the India file)."""
    if not isinstance(value, str):
        return None
    cleaned = ''.join(ch for ch in value if not is_control(ch))
    folded = ' '.join(cleaned.split())[:limit]
    return folded or None


def is_control(ch: str) -> bool:
    """A control character or a lone surrogate (Unicode categories Cc and Cs), never kept."""
    return unicodedata.category(ch) in ('Cc', 'Cs')


def kind_of(tags: dict) -> str | None:
    """hospital, clinic (only with emergency=yes) or None, the rule of the Overpass query."""
    if tags.get('amenity') == 'hospital' or tags.get('healthcare') == 'hospital':
        return KIND_HOSPITAL
    if (tags.get('amenity') == 'clinic' or tags.get('healthcare') == 'clinic') and text(tags.get('emergency')) == 'yes':
        return KIND_CLINIC
    return None


def address_of(tags: dict) -> str | None:
    """The addr:* tags that are there, in this order: house number and street, suburb, city
    (else district), state, postcode. Nothing is made up; no tag, no part."""
    street = text(tags.get('addr:street'))
    number = text(tags.get('addr:housenumber'))
    parts = [f'{number} {street}' if street and number else street, text(tags.get('addr:suburb')),
             text(tags.get('addr:city')) or text(tags.get('addr:district')), text(tags.get('addr:state')),
             text(tags.get('addr:postcode'))]
    joined = ', '.join(part for part in parts if part)
    return joined[:ADDRESS_MAX_LENGTH] or None


def in_india_box(latitude: float, longitude: float) -> bool:
    south, north, west, east = INDIA_BOX
    return south <= latitude <= north and west <= longitude <= east


def row_of(osm_type: str, osm_id: int, latitude: float, longitude: float, tags: dict) -> dict | None:
    """One output row, or None when the place is not a kind the lookup returns."""
    kind = kind_of(tags)
    if kind is None:
        return None
    return {
        'type': osm_type,
        'id': osm_id,
        'lat': round(latitude, COORDINATE_DECIMALS),
        'lon': round(longitude, COORDINATE_DECIMALS),
        'kind': kind,
        # As the Overpass client of issue #95: the name tag, else name:en.
        'name': text(tags.get('name')) or text(tags.get('name:en')),
        'amenity': text(tags.get('amenity'), TAG_MAX_LENGTH),
        'healthcare': text(tags.get('healthcare'), TAG_MAX_LENGTH),
        'emergency': text(tags.get('emergency'), TAG_MAX_LENGTH),
        'phone': text(tags.get('phone')) or text(tags.get('contact:phone')),
        'address': address_of(tags),
    }


class Box:
    """A bounding box that grows point by point."""

    __slots__ = ('south', 'north', 'west', 'east')

    def __init__(self):
        self.south = self.west = math.inf
        self.north = self.east = -math.inf

    def add(self, latitude: float, longitude: float) -> None:
        self.south, self.north = min(self.south, latitude), max(self.north, latitude)
        self.west, self.east = min(self.west, longitude), max(self.east, longitude)

    def add_box(self, other: 'Box') -> None:
        if not other.empty:
            self.add(other.south, other.west)
            self.add(other.north, other.east)

    @property
    def empty(self) -> bool:
        return self.south == math.inf

    def centre(self) -> tuple[float, float]:
        return (self.south + self.north) / 2, (self.west + self.east) / 2


class Stats:
    def __init__(self):
        self.kinds = {kind: 0 for kind in KINDS}
        self.types = {osm_type: 0 for osm_type in OSM_TYPES}
        self.dropped = {'not_a_kind': 0, 'no_point': 0, 'outside_india': 0, 'duplicate': 0}

    def as_manifest(self) -> dict:
        return {'kinds': dict(self.kinds), 'types': dict(self.types), 'dropped': dict(self.dropped)}


def _float(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def read_places(path: str, stats: Stats):
    """Yields the rows of an OSM XML file in file order (osmium sorts by type, then id).

    Keeps the point of every node and the box of every way while it reads, since ways need
    their nodes and relations their members; the tags of an element are dropped once it is
    done. A member that is not in the file (cut off by the extract's border) is left out of
    the box; an element with no point at all is dropped.
    """
    nodes: dict[int, tuple[float, float]] = {}
    ways: dict[int, Box] = {}
    seen = set()
    for _event, element in ET.iterparse(path, events=('end',)):
        tag = element.tag
        if tag not in OSM_TYPES:
            continue
        try:
            osm_id = int(element.get('id'))
        except (TypeError, ValueError):
            element.clear()
            continue
        tags = {t.get('k'): t.get('v') for t in element.findall('tag')}
        point = None
        if tag == 'node':
            latitude, longitude = _float(element.get('lat')), _float(element.get('lon'))
            if latitude is not None and longitude is not None:
                nodes[osm_id] = (latitude, longitude)
                point = (latitude, longitude)
        elif tag == 'way':
            box = Box()
            for nd in element.findall('nd'):
                ref = nodes.get(_int(nd.get('ref')))
                if ref is not None:
                    box.add(*ref)
            ways[osm_id] = box
            point = None if box.empty else box.centre()
        else:
            box = Box()
            for member in element.findall('member'):
                ref = _int(member.get('ref'))
                if member.get('type') == 'node' and ref in nodes:
                    box.add(*nodes[ref])
                elif member.get('type') == 'way' and ref in ways:
                    box.add_box(ways[ref])
            point = None if box.empty else box.centre()
        element.clear()
        if kind_of(tags) is None:
            # Member nodes and ways without the tags, and clinics without emergency=yes.
            if tags and (tags.get('amenity') in ('hospital', 'clinic') or tags.get('healthcare')):
                stats.dropped['not_a_kind'] += 1
            continue
        if point is None:
            stats.dropped['no_point'] += 1
            continue
        if not in_india_box(*point):
            stats.dropped['outside_india'] += 1
            continue
        if (tag, osm_id) in seen:
            stats.dropped['duplicate'] += 1
            continue
        seen.add((tag, osm_id))
        row = row_of(tag, osm_id, point[0], point[1], tags)
        stats.kinds[row['kind']] += 1
        stats.types[tag] += 1
        yield row


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_source_date(value: str) -> datetime.datetime:
    """The extract's data time, as osmium fileinfo prints it (2026-12-05T21:22:02Z)."""
    try:
        parsed = datetime.datetime.strptime(value.strip(), SOURCE_DATE_FORMAT)
    except (AttributeError, ValueError) as exc:
        raise ValueError(f'source date {value!r} is not YYYY-MM-DDTHH:MM:SSZ') from exc
    return parsed.replace(tzinfo=datetime.timezone.utc)


def data_name(source_date: datetime.datetime) -> str:
    return f'hospitals-{source_date:%Y%m%d}.jsonl.gz'


def write_rows(rows, path: str) -> tuple[str, int, int]:
    """Writes the rows as gzip compressed JSON Lines with no file name or time in the gzip
    header. Returns the sha256, the size in bytes and the row count."""
    count = 0
    with open(path, 'wb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0, compresslevel=9) as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8'))
            out.write(b'\n')
            count += 1
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest(), os.path.getsize(path), count


def manifest_of(*, file_name: str, sha256: str, size: int, row_count: int, source_date: datetime.datetime,
                source_url: str, source_file: str, source_md5: str, osmium_version: str, stats: Stats,
                generated_at: datetime.datetime) -> dict:
    return {
        'schema': SCHEMA,
        'file': file_name,
        'sha256': sha256,
        'bytes': size,
        'rowCount': row_count,
        'counts': stats.as_manifest(),
        'sourceDate': source_date.strftime(SOURCE_DATE_FORMAT),
        'source': {'name': 'Geofabrik India extract of OpenStreetMap', 'url': source_url, 'file': source_file,
                   'md5': source_md5},
        'generator': f'{GENERATOR} (osmium {osmium_version})' if osmium_version else GENERATOR,
        'generatedAt': generated_at.strftime(SOURCE_DATE_FORMAT),
        'licence': LICENCE,
        'licenceUrl': LICENCE_URL,
        'attribution': ATTRIBUTION,
        'copyrightUrl': COPYRIGHT_URL,
    }


def build(input_path: str, out_dir: str, source_date: datetime.datetime, source_url: str = '',
          source_file: str = '', source_md5: str = '', osmium_version: str = '',
          now: datetime.datetime | None = None) -> dict:
    """Reads the filtered extract, writes the data file and the manifest into out_dir and
    returns the manifest. The manifest is written last."""
    os.makedirs(out_dir, exist_ok=True)
    stats = Stats()
    name = data_name(source_date)
    sha256, size, count = write_rows(read_places(input_path, stats), os.path.join(out_dir, name))
    manifest = manifest_of(
        file_name=name, sha256=sha256, size=size, row_count=count, source_date=source_date,
        source_url=source_url, source_file=source_file, source_md5=source_md5, osmium_version=osmium_version,
        stats=stats, generated_at=now or datetime.datetime.now(datetime.timezone.utc),
    )
    with open(os.path.join(out_dir, MANIFEST_NAME), 'w', encoding='utf-8') as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=1, sort_keys=True)
        handle.write('\n')
    return manifest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--input', required=True, help='OSM XML from osmium tags-filter')
    parser.add_argument('--out', required=True, help='output folder')
    parser.add_argument('--source-date', required=True, help='data time of the extract, YYYY-MM-DDTHH:MM:SSZ')
    parser.add_argument('--source-url', default='', help='the extract that was downloaded')
    parser.add_argument('--source-file', default='', help='its file name')
    parser.add_argument('--source-md5', default='', help='its md5 from the Geofabrik .md5 file')
    parser.add_argument('--osmium-version', default='', help='for the manifest generator field')
    parser.add_argument('--check-row-count', action='store_true',
                        help=f'fail unless the row count is from {ROW_FLOOR} to {ROW_CEILING} (a real India extract)')
    args = parser.parse_args(argv)
    try:
        source_date = parse_source_date(args.source_date)
    except ValueError as exc:
        parser.error(str(exc))
    manifest = build(args.input, args.out, source_date, args.source_url, args.source_file, args.source_md5,
                     args.osmium_version)
    counts = manifest['counts']
    print(f"wrote {manifest['file']} rows={manifest['rowCount']} bytes={manifest['bytes']} "
          f"sha256={manifest['sha256']} source_date={manifest['sourceDate']}")
    print('kinds ' + ' '.join(f'{k}={v}' for k, v in counts['kinds'].items()))
    print('types ' + ' '.join(f'{k}={v}' for k, v in counts['types'].items()))
    print('dropped ' + ' '.join(f'{k}={v}' for k, v in counts['dropped'].items()))
    if args.check_row_count and not ROW_FLOOR <= manifest['rowCount'] <= ROW_CEILING:
        print(f"error: {manifest['rowCount']} rows, expected {ROW_FLOOR} to {ROW_CEILING}", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
