"""Tiny .env reader. Values already set in the environment always win."""

import os


def load_env_file(path, environ=None):
    environ = os.environ if environ is None else environ
    if not os.path.isfile(path):
        return []
    loaded = []
    with open(path, encoding="utf-8-sig") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key and key not in environ:
                environ[key] = value
                loaded.append(key)
    return loaded
