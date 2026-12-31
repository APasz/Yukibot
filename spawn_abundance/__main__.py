"""Validate a v2 configuration and inspect patches without modifying an installation."""

from argparse import ArgumentParser, Namespace
import json
from pathlib import Path
from typing import Literal, get_args
import xml.etree.ElementTree as ET

from .catalogue import read_catalogue
from .generator import build_patches
from .models import SpawnConfig, decode_config


PatchName = Literal["entitygroups", "spawning"]


class _Options(Namespace):
    schema: bool = False
    directory: Path | None = None
    configuration: Path | None = None
    undead_legacy: bool = False
    xml: PatchName | None = None


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", help="7 Days to Die installation")
    parser.add_argument("configuration", type=Path, nargs="?", help="v2 JSON file")
    parser.add_argument("--undead-legacy", action="store_true", help="include Undead Legacy XML")
    parser.add_argument("--xml", choices=get_args(PatchName), help="print the selected XML patch")
    parser.add_argument("--schema", action="store_true", help="print the configuration JSON schema")
    args = parser.parse_args(namespace=_Options())
    if args.schema:
        print(json.dumps(SpawnConfig.model_json_schema(), indent=2))
        return
    if not args.directory or not args.configuration:
        parser.error("Specify the game directory and configuration file.")
    try:
        config = SpawnConfig.model_validate(decode_config(args.configuration.read_bytes()))
        catalogue = read_catalogue(args.directory, undead_legacy=args.undead_legacy)
        patches = build_patches(catalogue, config)
    except (OSError, ValueError, ET.ParseError) as error:
        parser.error(str(error))
    if args.xml:
        print(ET.tostring(patches[f"{args.xml}.xml"], encoding="unicode"))
    else:
        redirects = len(patches["spawning.xml"])
        print(f"Validated {len(catalogue.spawners)} outdoor spawners. Generated {redirects} redirect{'s' if redirects != 1 else ''}.")


if __name__ == "__main__":
    main()
