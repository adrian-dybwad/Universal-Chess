"""CLI entrypoint: ``python -m universalchess.tls [config_dir] [--force]``."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from . import current_mdns_name, ensure_certificates

_DEFAULT_CONFIG_DIR = "/opt/universalchess/config"


def main(argv=None) -> int:
    """Ensure a hostname-matching TLS leaf exists for the current hostname."""
    parser = argparse.ArgumentParser(
        prog="universalchess.tls",
        description="Ensure a hostname-matching self-signed TLS leaf exists.",
    )
    parser.add_argument(
        "config_dir",
        nargs="?",
        default=os.environ.get("DGTCM_CONFIG_DIR", _DEFAULT_CONFIG_DIR),
        help="Config directory containing the ssl/ subdirectory.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate even when the existing certificate is valid.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logger = logging.getLogger("universalchess.tls")

    try:
        cert_path, _key_path, regenerated = ensure_certificates(
            Path(args.config_dir), force=args.force
        )
    except Exception as exc:  # noqa: BLE001 -- CLI surfaces any failure to the unit
        logger.error("TLS: %s", exc)
        return 1

    if regenerated:
        print(f"::: TLS leaf generated for {current_mdns_name()} at {cert_path}")
    else:
        print(f"::: TLS leaf already valid for {current_mdns_name()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
