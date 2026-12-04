from __future__ import annotations

import io
import json
import unittest

from frontend.arcade import track_client


class LargeStreamTest(unittest.TestCase):
    """O resultado grande e lido em fatias e deve sair igual ao ``json.loads``."""

    def test_large_result_matches_json_loads(self):
        payload = {
            "races": [{"race": {"trajectories_2d": {"a": [[1.0, 2.0, None]] * 90_000}}}],
            "empty": {},
            "text": "pista é [ok], {sim}",
        }
        data = json.dumps(payload)
        self.assertGreater(len(data), track_client._LARGE_JSON_CHARS)
        body = f"event: done\ndata: {data}\n\n".encode()

        events = list(track_client._iter_sse(io.BytesIO(body)))

        self.assertEqual(events, [("done", payload)])


if __name__ == "__main__":
    unittest.main()
