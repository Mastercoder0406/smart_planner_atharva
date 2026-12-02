import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import weather as W


class FakeHTTP:
    def __init__(self, payload=None, boom=False): self.payload, self.boom, self.calls = payload, boom, []
    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if self.boom: raise ConnectionError("offline")
        payload = self.payload
        return type("R", (), {"json": lambda s: payload})()


OK = {"cod": 200, "weather": [{"main": "Rain"}], "name": "Thane"}


class Weather(unittest.TestCase):
    def setUp(self): W._CACHE.clear()

    def test_ok_uses_https_and_coordinates(self):
        h = FakeHTTP(OK); r = W.fetch_weather("KEY", 19.2575, 72.981, http=h, now=1000)
        self.assertEqual((r["condition"], r["status"]), ("Rain", "ok")); self.assertTrue(h.calls[0][0].startswith("https://"))
        self.assertEqual((h.calls[0][1]["lat"], h.calls[0][1]["lon"]), (19.2575, 72.981))

    def test_one_api_call_shared_by_three_mode_requests(self):
        h = FakeHTTP(OK)
        for _ in range(3): W.fetch_weather("KEY", 19.2575, 72.981, http=h, now=1000)
        self.assertEqual(len(h.calls), 1)
        W.fetch_weather("KEY", 19.2575, 72.981, http=h, now=1000 + 601); self.assertEqual(len(h.calls), 2)   # TTL expiry

    def test_no_key_and_failures_are_explicit_unknown(self):
        self.assertEqual(W.fetch_weather(None, 1, 1)["status"], "no_api_key")
        r = W.fetch_weather("KEY", 1, 1, http=FakeHTTP(boom=True), now=1000); self.assertEqual((r["condition"], r["status"]), ("Unknown", "unavailable"))
        r = W.fetch_weather("KEY", 2, 2, http=FakeHTTP({"cod": 401, "message": "bad key"}), now=1000); self.assertEqual(r["status"], "unavailable")

    def test_failure_retried_after_60s(self):
        h = FakeHTTP(boom=True); W.fetch_weather("KEY", 1, 1, http=h, now=1000); W.fetch_weather("KEY", 1, 1, http=h, now=1030); self.assertEqual(len(h.calls), 1)
        W.fetch_weather("KEY", 1, 1, http=h, now=1061); self.assertEqual(len(h.calls), 2)

    def test_routing_condition_mapping(self):
        self.assertEqual([W.routing_condition(x) for x in ("Rain", "Drizzle", "Thunderstorm", "Snow", "Clouds", "Clear", "Unknown", None)],
                         ["Rain", "Rain", "Rain", "Snow", "Clear", "Clear", "Unknown", "Unknown"])


if __name__ == "__main__":
    unittest.main()
