#!/usr/bin/env python3
"""Download every feature from one or more ArcGIS FeatureServer layers.

This script is configured for the Virginia Passenger Rail Stations service,
but --service-url lets you use it with another public FeatureServer.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_SERVICE_URL = (
    "https://services9.arcgis.com/9oDT7ErWemWCzvY7/arcgis/rest/services/"
    "Virginia_Passenger_Rail_Stations/FeatureServer"
)


def get_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    """Make a GET request and raise a useful error for HTTP/ArcGIS failures."""
    request_url = f"{url}?{urlencode(params)}"
    request = Request(
        request_url,
        headers={"User-Agent": "arcgis-feature-extractor/1.0"},
    )

    try:
        with urlopen(request, timeout=60) as response:
            data = json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"HTTP {error.code} while requesting {url}") from error
    except URLError as error:
        raise RuntimeError(f"Could not reach {url}: {error.reason}") from error

    if "error" in data:
        error = data["error"]
        details = "; ".join(error.get("details", []))
        raise RuntimeError(
            f"ArcGIS error {error.get('code')}: {error.get('message')} {details}"
        )

    return data


def discover_layers(service_url: str) -> list[dict[str, Any]]:
    """Return the service's feature-layer IDs and names."""
    metadata = get_json(service_url, {"f": "json"})
    return metadata.get("layers", [])


def download_layer(
    service_url: str,
    layer_id: int,
    where: str = "1=1",
) -> tuple[str, dict[str, Any]]:
    """Download all matching features from a layer as one GeoJSON object."""
    layer_url = f"{service_url.rstrip('/')}/{layer_id}"
    layer_metadata = get_json(layer_url, {"f": "json"})

    layer_name = layer_metadata.get("name", f"layer_{layer_id}")
    object_id_field = layer_metadata.get("objectIdField", "OBJECTID")
    page_size = int(layer_metadata.get("maxRecordCount", 2000))
    offset = 0
    all_features: list[dict[str, Any]] = []

    while True:
        params = {
            "f": "geojson",
            "where": where,
            "outFields": "*",
            "returnGeometry": "true",
            # GeoJSON conventionally uses WGS 84 longitude/latitude.
            "outSR": 4326,
            "orderByFields": f"{object_id_field} ASC",
            "resultOffset": offset,
            "resultRecordCount": page_size,
        }
        page = get_json(f"{layer_url}/query", params)
        features = page.get("features", [])
        all_features.extend(features)

        print(
            f"Layer {layer_id} ({layer_name}): "
            f"downloaded {len(all_features)} features"
        )

        # An extra empty request is harmless if a server omits the transfer flag.
        more_available = page.get("exceededTransferLimit", False)
        if not features or (not more_available and len(features) < page_size):
            break

        offset += len(features)

    geojson = {
        "type": "FeatureCollection",
        "name": layer_name,
        "features": all_features,
    }
    return layer_name, geojson


def safe_filename(name: str) -> str:
    """Turn a layer name into a portable filename."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").lower()
    return cleaned or "layer"


def write_geojson(path: Path, geojson: dict[str, Any]) -> None:
    """Write a GeoJSON object to disk."""
    path.write_text(json.dumps(geojson, indent=2), encoding="utf-8")


def write_csv(path: Path, geojson: dict[str, Any]) -> None:
    """Write attributes plus geometry columns to CSV."""
    features = geojson.get("features", [])
    property_names = sorted(
        {key for feature in features for key in feature.get("properties", {}).keys()}
    )
    geometry_fields = [
        "__geometry_type",
        "__longitude",
        "__latitude",
        "__geometry_json",
    ]

    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=property_names + geometry_fields)
        writer.writeheader()

        for feature in features:
            row = dict(feature.get("properties", {}))
            geometry = feature.get("geometry") or {}
            coordinates = geometry.get("coordinates")
            row["__geometry_type"] = geometry.get("type")
            row["__longitude"] = None
            row["__latitude"] = None

            if geometry.get("type") == "Point" and coordinates:
                row["__longitude"] = coordinates[0]
                row["__latitude"] = coordinates[1]

            row["__geometry_json"] = json.dumps(geometry, separators=(",", ":"))
            writer.writerow(row)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Extract all features from an ArcGIS FeatureServer."
    )
    parser.add_argument("--service-url", default=DEFAULT_SERVICE_URL)
    parser.add_argument(
        "--layers",
        type=int,
        nargs="*",
        help="Layer IDs to extract. Default: every feature layer in the service.",
    )
    parser.add_argument(
        "--where",
        default="1=1",
        help='ArcGIS SQL filter, for example: "Zone = 2". Default: 1=1.',
    )
    parser.add_argument("--output-dir", type=Path, default=Path("rail_station_data"))
    parser.add_argument(
        "--no-csv",
        action="store_true",
        help="Write GeoJSON only.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    available_layers = discover_layers(args.service_url)
    available_by_id = {int(layer["id"]): layer for layer in available_layers}

    selected_ids = args.layers or list(available_by_id)
    missing = [layer_id for layer_id in selected_ids if layer_id not in available_by_id]
    if missing:
        raise ValueError(
            f"Layer IDs not found: {missing}. "
            f"Available IDs: {sorted(available_by_id)}"
        )

    for layer_id in selected_ids:
        layer_name, geojson = download_layer(
            args.service_url,
            layer_id,
            args.where,
        )
        stem = safe_filename(layer_name)
        geojson_path = args.output_dir / f"{stem}.geojson"
        write_geojson(geojson_path, geojson)
        print(f"Saved {geojson_path}")

        if not args.no_csv:
            csv_path = args.output_dir / f"{stem}.csv"
            write_csv(csv_path, geojson)
            print(f"Saved {csv_path}")


if __name__ == "__main__":
    main()
