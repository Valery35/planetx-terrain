import threading
import unittest
from urllib.request import urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError
import json
from search import build, handler, ThreadingHTTPServer


class TestAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(build()))
        cls.base = "http://127.0.0.1:%s/v1/search?" % cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, **params):
        with urlopen(self.base + urlencode(params), timeout=3) as r:
            self.assertEqual(r.headers["Access-Control-Allow-Origin"], "*")
            return json.load(r)

    def test_place(self):
        for q in ["Красноуфимск", "KRASNOUFIMSK"]:
            result = self.get(q=q, bbox="57.70,56.55,57.85,56.68")
            self.assertEqual(result["spatial_mode"], "place_point")
            self.assertIn("ams-no40-11", [x["id"] for x in result["items"]])
        self.assertEqual(self.get(q="Красноуфимск", bbox="0,0,1,1")["total"], 0)

    def test_sheet(self):
        for key in ["О-40-XXXIV", "O 40 XXXIV", "o40xxxiv"]:
            self.assertEqual(self.get(sheet=key, scale=200000)["items"][0]["report_number"], "100341")
            self.assertGreater(self.get(q=key)["total"], 0)
        self.assertEqual(self.get(sheet="NO-40-11", access="record")["total"], 0)

    def test_time(self):
        self.assertTrue(self.get(q="Ленинград", year=1940)["total"])
        self.assertFalse(self.get(q="Ленинград", year=1943)["total"])
        self.assertFalse(self.get(sheet="NO 40-11", year=1940)["total"])
        self.assertTrue(self.get(q="Беляев", **{"from":1967,"to":1968})["total"])

    def test_access(self):
        self.assertTrue(self.get(q="Красноуфимск", year=2018, topic="forestry",
                                 access="record", source="gov66", region="Свердлов")["total"])
        self.assertTrue(self.get(q="GADM", access="provider")["total"])
        self.assertFalse(self.get(q="GADM", access="file")["total"])

    def test_paging(self):
        first = self.get(limit=2)
        self.assertEqual(first["items"][1], self.get(offset=1, limit=1)["items"][0])
        self.assertEqual(self.get(offset=first["total"])["items"], [])

    def test_bad_queries(self):
        for raw in ["year=x", "foo=1", "limit=201", "bbox=nan,1,2,3", "year=1990&to=2010",
                    "from=2021&to=2019", "q=a&q=b", "access=image", "bbox=4,3,2,1"]:
            with self.assertRaises(HTTPError) as error:
                urlopen(self.base + raw, timeout=3)
            self.assertEqual(error.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
