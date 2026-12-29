"""Build the static catalogue or run a read-only HTTP search API (Python 3.10+)."""
import argparse
import json
import re
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parent
PLACES = {
    "Красноуфимск": {
        "point": [57.76897, 56.61399],
        "credit": "GeoNames CC BY 4.0",
        "url": "https://www.geonames.org/542199/krasnoufimsk.html",
        "aliases": ["Красноуфимск", "Krasnoufimsk"],
        "ids": ["gov66-43-2018", "ams-no40-11", "krasnoufimsk-962", "rfgf-100341-1967"],
    }
}


def norm(value):
    text = unicodedata.normalize("NFKC", str(value)).casefold().replace("\u0451", "е")
    return " ".join(re.findall(r"[^\W_]+", text))


def sheet_key(value):
    return norm(value).replace(" ", "").translate(str.maketrans("онхі", "onxi"))


def period(item):
    if "years" in item:
        return item["years"]
    year = item.get("year")
    if item.get("document_date"):
        year = int(item["document_date"][:4])
    return [year, year] if year else None


def build(root=ROOT):
    def read(path):
        file = (root / path).resolve()
        if not file.is_relative_to(root.parent) or file.suffix != ".json":
            raise ValueError(path)
        doc = json.loads(file.read_text(encoding="utf-8"))
        if doc["version"] != 1:
            raise ValueError(path)
        return doc

    index = read("index.json")
    sources = read(index["sources"])["sources"]
    by_id = {s["id"]: s for s in sources}
    if len(by_id) != len(sources):
        raise ValueError("duplicate source")
    topics = {"boundaries": "Административные границы"}
    rows = []
    for c in index["collections"]:
        doc = read(c["path"])
        if doc["topic"] != c["id"] or len(doc["items"]) != c["count"]:
            raise ValueError(c["path"])
        topics[c["id"]] = c["title"]
        rows.extend(dict(x, topic=c["id"]) for x in doc["items"])
    rows.extend(read(index["references"])["items"])
    seen = set()
    for item in rows:
        key = item["id"]
        src = by_id[item["source_id"]]
        if key in seen or src["topic"] != item["topic"]:
            raise ValueError(key)
        seen.add(key)
        if item["access"] not in ("file", "record", "provider"):
            raise ValueError(key)
        url = urlsplit(item["url"])
        if url.scheme != "https" or not url.hostname or url.username:
            raise ValueError(key)
        item["period"] = period(item)
        words = [item.get(k, "") for k in ("title", "region", "author", "report_number",
                                            "sheet", "topic", "kind", "scale_denominator")]
        words.extend([topics[item["topic"]], src["name"], sheet_key(item.get("sheet", ""))])
        for place, details in PLACES.items():
            if key in details["ids"]:
                item["place"] = place
                words.extend(details["aliases"])
        item["tokens"] = sorted(set(norm(" ".join(map(str, words))).split()))
    return dict(version=1, sources=sources, places=PLACES, items=rows)


def search(data, params):
    allowed = {"q", "year", "from", "to", "sheet", "topic", "access", "scale",
               "source", "bbox", "region", "offset", "limit"}
    if params.keys() - allowed or any(not v.strip() for v in params.values()):
        raise ValueError("unknown or empty parameter")
    p = {k: v.strip() for k, v in params.items()}

    def number(key, default, low, high):
        if key not in p:
            return default
        if not p[key].isascii() or not p[key].isdigit() or not low <= int(p[key]) <= high:
            raise ValueError(key)
        return int(p[key])

    offset = number("offset", 0, 0, 10000000)
    limit = number("limit", 50, 1, 200)
    scale = number("scale", None, 1, 1000000000)
    year = number("year", None, 1, 9999)
    start, end = number("from", 1, 1, 9999), number("to", 9999, 1, 9999)
    if start > end or (year and ("from" in p or "to" in p)):
        raise ValueError("year range")
    if year:
        start = end = year
    if "access" in p and p["access"] not in ("file", "record", "provider"):
        raise ValueError("access")
    if "bbox" in p:
        try:
            west, south, east, north = map(float, p["bbox"].split(","))
        except ValueError:
            raise ValueError("bbox") from None
        if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
            raise ValueError("bbox")
    query = norm(p.get("q", ""))
    if ("q" in p and not query) or len(query) > 256:
        raise ValueError("q")
    terms = query.split()
    if re.fullmatch(r"[nн]?[oо]\s*\d+\s*(?:\d+|[ivxіх]+)", query):
        terms = [sheet_key(query)]
    found = []
    for item in data["items"]:
        if any(p[k] != item[field] for k, field in
               (("access", "access"), ("topic", "topic"), ("source", "source_id")) if k in p):
            continue
        if "region" in p and norm(p["region"]) not in norm(item["region"]):
            continue
        if "sheet" in p and (not item.get("sheet") or sheet_key(p["sheet"]) != sheet_key(item["sheet"])):
            continue
        if scale and item.get("scale_denominator") != scale:
            continue
        if {"year", "from", "to"} & p.keys():
            span = item["period"]
            if not span or span[0] > end or span[1] < start:
                continue
        if "bbox" in p:
            if "place" not in item:
                continue
            lon, lat = data["places"][item["place"]]["point"]
            if not (west <= lon <= east and south <= lat <= north):
                continue
        tokens = item["tokens"]
        if not all(any(t == word or (len(word) >= 3 and not word.isdigit() and t.startswith(word))
                       for t in tokens) for word in terms):
            continue
        score = sum(w in tokens for w in terms) + 2 * bool(query and query in norm(item["title"]))
        found.append((-score, item["id"], item))
    found.sort()
    page = [x for _, _, x in found[offset:offset+limit]]
    return dict(total=len(found), offset=offset, limit=limit, items=page,
                spatial_mode="place_point" if "bbox" in p else None,
                places={k: v for k, v in data["places"].items() if any(i.get("place") == k for i in page)})

def handler(data):
    class API(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Keep search queries out of logs.

        def reply(self, status, body):
            raw = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if len(self.path) > 4096:
                return self.reply(414, {"error": "query too long"})
            try:
                url = urlsplit(self.path)
                if url.path == "/health":
                    return self.reply(200, {"items": len(data["items"]), "version": 1})
                if url.path != "/v1/search":
                    return self.reply(404, {"error": "not found"})
                pairs = parse_qsl(url.query, keep_blank_values=True, max_num_fields=16,
                                  strict_parsing=True, errors="strict")
                if len(pairs) != len(dict(pairs)):
                    raise ValueError("duplicate parameter")
                response = search(data, dict(pairs))
            except ValueError as exc:
                return self.reply(400, {"error": str(exc)[:120]})
            self.reply(200, response)
    return API


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("command", choices=["build", "check", "serve"])
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=8787)
    args = cli.parse_args()
    data = build()
    path = ROOT / "search.json"
    if args.command == "build":
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    elif args.command == "check":
        if json.loads(path.read_text(encoding="utf-8")) != data:
            cli.error("stale index: run python3 catalogs/search.py build")
    else:
        with ThreadingHTTPServer((args.host, args.port), handler(data)) as server:
            server.serve_forever()
