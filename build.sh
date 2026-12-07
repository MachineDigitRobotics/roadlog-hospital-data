#!/bin/bash
# Rebuild the hospital file from a Geofabrik India extract (see README.md).
# usage: ./build.sh india-YYMMDD.osm.pbf [output-folder]
# needs: osmium-tool and python 3.10 or newer (standard library only)
set -euo pipefail
PBF=${1:?usage: ./build.sh india-YYMMDD.osm.pbf [output-folder]}
OUT=${2:-out}
HERE=$(cd "$(dirname "$0")" && pwd)
URL=https://download.geofabrik.de/asia/india/$(basename "$PBF")

# The data time of the extract, from its header.
source_date="$(osmium fileinfo -g header.option.osmosis_replication_timestamp "${PBF}")"
if [ -z "${source_date}" ]; then source_date="$(osmium fileinfo -g header.option.timestamp "${PBF}")"; fi
if ! [[ "${source_date}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
  echo "The extract has no data time in its header." >&2
  exit 1
fi
work=$(mktemp -d)
trap 'rm -rf "${work}"' EXIT
md5="$(md5sum "${PBF}" | cut -d' ' -f1)"

# Every node, way and relation tagged amenity or healthcare hospital or clinic (tags.txt), with all
# its tags and the nodes and member ways it references.
# shellcheck disable=SC2046
osmium tags-filter "${PBF}" $(cat "${HERE}/tags.txt") -f osm -o "${work}/filtered.osm"
python3 "${HERE}/hospital_extract.py" --input "${work}/filtered.osm" \
  --out "${OUT}" --source-date "${source_date}" --source-url "${URL}" \
  --source-file "$(basename "${PBF}")" --source-md5 "${md5}" \
  --osmium-version "$(osmium --version | head -1 | awk '{print $3}')" --check-row-count
ls -l "${OUT}"
