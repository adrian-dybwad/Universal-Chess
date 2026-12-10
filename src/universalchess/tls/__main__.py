# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""CLI entrypoint: ``python -m universalchess.tls [config_dir] [--force]``."""

import argparse
import logging
import os
import sys
from pathlib import Path

from . import current_mdns_name, ensure_certificates
from .leaf import InvalidCertificateNameError

_DEFAULT_CONFIG_DIR = "/opt/universalchess/config"


def main(argv=None) -> int:
    """Ensure a hostname-matching TLS leaf exists for the current hostname.

    A config dir that cannot be written and a hostname no certificate can carry
    are one ``TLS: ...`` line on stderr and exit status 1. Anything else is a
    defect and raises, so the unit's journal gets the traceback.
    """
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

    try:
        cert_path, _key_path, regenerated = ensure_certificates(
            Path(args.config_dir), force=args.force
        )
    except (OSError, InvalidCertificateNameError) as exc:
        sys.stderr.write(f"TLS: {exc}\n")
        return 1

    if regenerated:
        print(f"::: TLS leaf generated for {current_mdns_name()} at {cert_path}")
    else:
        print(f"::: TLS leaf already valid for {current_mdns_name()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
