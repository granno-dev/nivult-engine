from __future__ import annotations

import json
import subprocess

import orjson

from .qualita_dati import campi_esportati

_ORJSON_OPTIONS = orjson.OPT_APPEND_NEWLINE | orjson.OPT_PASSTHROUGH_DATETIME


def riga_orjson(record: dict) -> bytes:
    try:
        return orjson.dumps(campi_esportati(record), option=_ORJSON_OPTIONS, default=str)
    except (TypeError, ValueError):
        return (json.dumps(campi_esportati(record), ensure_ascii=False, default=str)
                + "\n").encode()


class PigzWriter:
    def __init__(self, percorso: str):
        self._output = open(percorso, "wb")  # noqa: SIM115 - lifetime della classe
        self._process = subprocess.Popen(
            ["/usr/bin/pigz", "-1", "-c"], stdin=subprocess.PIPE, stdout=self._output)
        self._closed = False

    def write(self, value: str | bytes) -> int:
        data = value.encode() if isinstance(value, str) else value
        return self._process.stdin.write(data)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._process.stdin.close()
            returncode = self._process.wait()
            if returncode:
                raise RuntimeError(f"pigz terminato con exit code {returncode}")
        finally:
            self._output.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and self._process.poll() is None:
            self._process.kill()
        self.close()
