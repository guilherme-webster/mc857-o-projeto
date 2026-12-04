"""Busca de fotos de pilotos sem rede: respostas da API simuladas."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from frontend.arcade.driver_photos import fetch_driver_photos, load_driver_photos


def _fake_api(url: str) -> bytes:
    if "openf1" in url:
        row = {
            "first_name": "Kimi",
            "last_name": "Atual",
            "headshot_url": "https://upload.example/x.transform/1col/image.png",
        }
        return json.dumps([row]).encode()
    return b"bytes-da-imagem"


def _offline(url: str) -> bytes:
    raise OSError("sem rede")


class DriverPhotosTest(unittest.TestCase):
    def test_official_portrait_matches_a_longer_name_and_is_cached(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            photos = fetch_driver_photos(
                ["Andrea Kimi Atúal", "Sem Retrato"], Path(folder), _fake_api
            )
            self.assertEqual(list(photos), ["Andrea Kimi Atúal"])
            manifest = json.loads(Path(folder, "manifest.json").read_text())
            self.assertIn("/4col/", manifest["Andrea Kimi Atúal"]["url"])
            self.assertEqual(
                load_driver_photos(["Andrea Kimi Atúal"], Path(folder)), photos
            )

    def test_other_sources_from_old_manifests_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.img").write_bytes(b"x")
            Path(folder, "manifest.json").write_text(
                json.dumps({"X": {"source": "wikimedia", "local_file": "a.img"}})
            )
            self.assertEqual(load_driver_photos(["X"], Path(folder)), {})

    def test_network_failure_returns_no_photos(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(fetch_driver_photos(["X"], Path(folder), _offline), {})


if __name__ == "__main__":
    unittest.main()
