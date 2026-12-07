# Roadlog hospital data

Hospitals and emergency clinics in India, taken from OpenStreetMap, as one small file that is
rebuilt every day. Roadlog (https://roadlog.space) uses it to show an officer the nearest
hospitals to a crash point.

**Contains information from OpenStreetMap, available under the ODbL.**
(c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright. The licence is in
[LICENSE](LICENSE) (Open Database License 1.0, https://opendatacommons.org/licenses/odbl/1-0/).

## What is in a file

One release per data date, for example `hospitals-20261206`, with two files:

- `hospitals-YYYYMMDD.jsonl.gz`: one JSON object per line, gzip compressed, sorted by type and id.
  Fields: `type` (node, way or relation), `id` (the OpenStreetMap id), `lat`, `lon` (a way or a
  relation is placed at the centre of its bounding box), `kind` (`hospital` or `clinic`), `name`,
  `amenity`, `healthcare`, `emergency`, `phone` and `address` (built from the `addr:*` tags that
  exist; nothing is made up). Every value comes from OpenStreetMap. There is nothing about
  Roadlog's users, officers or crash records in these files.
- `hospitals-latest.json`: the manifest: row count, sha256 of the data file, the Geofabrik file it
  was built from (name, URL, md5), the data date, the generator and the licence.

What is kept: everything tagged `amenity=hospital` or `healthcare=hospital`, and clinics
(`amenity=clinic` or `healthcare=clinic`) only when they carry `emergency=yes`. Places outside a
loose box around India or without a point are dropped and counted in the manifest.

The first release is `hospitals-20261206`, built from `india-261206.osm.pbf` (data date
2026-12-06T21:21:20Z), 56,302 places. Published on 7 December 2026.

## How to rebuild it

1. Download an extract and its checksum from Geofabrik, for example
   https://download.geofabrik.de/asia/india/india-261206.osm.pbf and the `.md5` file next to it
   (old dated files are not kept for ever; use the current `india-latest.osm.pbf` for a new build).
2. Install `osmium-tool` (https://osmcode.org/osmium-tool/) and Python 3.10 or newer.
3. Run `./build.sh india-261206.osm.pbf out`.

`build.sh` runs `osmium tags-filter` with the tags in `tags.txt`, then `hospital_extract.py`
(standard library only), which writes the two files. The same input gives the same bytes.

## Files in this repository

- `tags.txt`: the osmium tag filter.
- `build.sh`: the steps above.
- `hospital_extract.py`: turns the filtered OpenStreetMap XML into the data file and manifest.
- `LICENSE`: attribution note and the ODbL 1.0 text.

## Questions

Open an issue here, or write to hello@roadlog.space.
