"""Runs in a one-off tracker container: one app and one development key for each name given.

    python make_keys.py <output file> <app name>...

The plain keys go to the output file only. Nothing is printed, so the container's log holds none.
"""

import json
import os
import sys
from pathlib import Path

import django

ENVIRONMENT = "development"


def main(output: str, names: list[str]) -> None:
    django.setup()
    from errors.keys import create_key
    from errors.models import App

    keys = {name: create_key(App.objects.create(name=name, display_name=name), ENVIRONMENT, "e2e")[1]
            for name in names}
    descriptor = os.open(Path(output), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(keys, file)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
