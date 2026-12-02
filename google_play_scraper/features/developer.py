import json
import re
from html import unescape
from itertools import islice
from sys import float_info
from typing import Any, Dict, Iterator, List
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from google_play_scraper.constants.regex import Regex
from google_play_scraper.constants.request import PLAY_STORE_BASE_URL
from google_play_scraper.exceptions import DeveloperCatalogError
from google_play_scraper.features.app import app
from google_play_scraper.utils.request import request_catalog

_RPC_ID = "qnKhOb"
_INITIAL_LAYOUTS = (21, 22)
_CONTINUATION_LAYOUTS = (6, 0)
_CLUSTER_FIELDS = [
    96,
    27,
    4,
    8,
    57,
    30,
    110,
    79,
    11,
    16,
    49,
    1,
    3,
    9,
    12,
    104,
    55,
    56,
    51,
    10,
    34,
    77,
]
_MAX_REPEATED_PAGES = 3

_INITIAL_FIELDS = {
    "title": (3,),
    "appId": (0, 0),
    "url": (10, 4, 2),
    "icon": (1, 3, 2),
    "developer": (14,),
    "currency": (8, 1, 0, 1),
    "price": (8, 1, 0, 0),
    "summaryHTML": (13, 1),
    "scoreText": (4, 0),
    "score": (4, 1),
}
_CONTINUATION_FIELDS = {
    "title": (2,),
    "appId": (12, 0),
    "url": (9, 4, 2),
    "icon": (1, 1, 0, 3, 2),
    "developer": (4, 0, 0, 0),
    "developerId": (4, 0, 0, 1, 4, 2),
    "currency": (7, 0, 3, 2, 1, 0, 1),
    "price": (7, 0, 3, 2, 1, 0, 0),
    "summaryHTML": (4, 1, 1, 1, 1),
    "scoreText": (6, 0, 2, 1, 0),
    "score": (6, 0, 2, 1, 1),
}
_REQUIRED_FIELDS = ("title", "appId", "url", "icon", "developer")


def _at(value, *path):
    for index in path:
        if not isinstance(value, list) or index >= len(value):
            return None
        value = value[index]
    return value


def _app_item(row, fields, *, default_free):
    item = {name: _at(row, *path) for name, path in fields.items()}
    for name in _REQUIRED_FIELDS:
        if not isinstance(item[name], str) or not item[name].strip():
            raise DeveloperCatalogError(f"Developer app is missing a valid {name}")
    try:
        item["url"] = urljoin(PLAY_STORE_BASE_URL, item["url"])
        if urlsplit(item["url"]).scheme not in ("https", "http"):
            raise ValueError("invalid scheme")
        if item.get("developerId"):
            item["developerId"] = parse_qs(urlsplit(item["developerId"]).query).get(
                "id", [None]
            )[0]
    except (AttributeError, TypeError, ValueError) as error:
        raise DeveloperCatalogError("Developer app has an invalid URL") from error

    for name in ("currency", "summaryHTML", "scoreText"):
        if item[name] is not None and not isinstance(item[name], str):
            raise DeveloperCatalogError(f"Developer app has an invalid {name}")
    price, score = item["price"], item["score"]
    if price is not None and (
        type(price) not in (int, float) or not 0 <= price <= float_info.max
    ):
        raise DeveloperCatalogError("Developer app has an invalid price")
    if score is not None and (type(score) not in (int, float) or not 0 <= score <= 5):
        raise DeveloperCatalogError("Developer app has an invalid score")
    item["price"] = 0 if price is None else price / 1_000_000
    item["free"] = default_free if price is None else price == 0
    if item["summaryHTML"] is not None:
        html = item["summaryHTML"].replace("<br>", "\n")
        item["summary"] = (
            unescape(re.sub(r"<[^>]*>", "", html))
            .replace("\r\n", "\n")
            .replace("\r", "\n")
        )
    return {name: value for name, value in item.items() if value is not None}


def _initial_page(html, numeric):
    data = None
    found = False
    for match in Regex.SCRIPT.finditer(html):
        block = match.group()
        key = Regex.KEY.search(block)
        if key is None or key.group(1) != "ds:3":
            continue
        payload = Regex.VALUE.search(block)
        if found or payload is None:
            raise DeveloperCatalogError("Invalid or duplicate developer script data")
        found = True
        try:
            data = json.loads(payload.group(1))
        except ValueError as error:
            raise DeveloperCatalogError("Invalid developer script JSON") from error

    if not found or not isinstance(data, list):
        raise DeveloperCatalogError(
            "Developer page is missing its expected script data"
        )
    layouts = _INITIAL_LAYOUTS if numeric else _INITIAL_LAYOUTS[::-1]
    section = _at(data, 0, 1, 0)
    for index in layouts:
        root = _at(section, index)
        if root is None:
            continue
        rows, token = _at(root, 0), _at(root, 1, 3, 1)
        if not isinstance(rows, list) or (
            token is not None and not isinstance(token, str)
        ):
            raise DeveloperCatalogError(
                "Invalid developer app layout or continuation token"
            )
        if rows or token:
            items = [
                _app_item(
                    row if index == 21 else _at(row, 0),
                    _INITIAL_FIELDS,
                    default_free=False,
                )
                for row in rows
            ]
            return items, token
    return [], None


def _continuation_payload(text):
    start = text.find("[")
    if start < 0:
        raise DeveloperCatalogError("Developer continuation contains no batch response")
    body = text[start:]
    for candidate in [*body.splitlines(), body]:
        try:
            frames = json.loads(candidate)
        except ValueError:
            continue
        if not isinstance(frames, list):
            continue
        for frame in frames:
            if _at(frame, 0) != "wrb.fr" or _at(frame, 1) != _RPC_ID:
                continue
            raw = _at(frame, 2)
            if len(frame) >= 3 and raw is None and _at(frame, 5, 0) == 5:
                return None
            if not isinstance(raw, str):
                raise DeveloperCatalogError("Unexpected developer continuation status")
            try:
                payload = json.loads(raw)
            except ValueError as error:
                raise DeveloperCatalogError(
                    "Invalid developer continuation JSON"
                ) from error
            if not isinstance(payload, list):
                raise DeveloperCatalogError("Invalid developer continuation payload")
            return payload
    raise DeveloperCatalogError("Developer continuation is missing its response frame")


def _continuation_page(payload, numeric):
    if payload is None:
        return [], None
    layouts = _CONTINUATION_LAYOUTS if numeric else _CONTINUATION_LAYOUTS[::-1]
    selected = None
    for index in layouts:
        rows = _at(payload, 0, index, 0)
        if not isinstance(rows, list):
            continue
        token = _at(payload, 0, index, 7, 1)
        if rows:
            selected = rows, token
            break
        if selected is None:
            selected = rows, token
    if selected is None:
        raise DeveloperCatalogError(
            "Developer continuation contains no recognized app layout"
        )
    rows, token = selected
    if token is not None and not isinstance(token, str):
        raise DeveloperCatalogError("Invalid developer continuation token")
    return [
        _app_item(row, _CONTINUATION_FIELDS, default_free=True) for row in rows
    ], token


def _request_continuation(token, lang, country):
    locale = urlencode({"hl": lang, "gl": country})
    url = (
        f"{PLAY_STORE_BASE_URL}/_/PlayStoreUi/data/batchexecute"
        f"?rpcids={_RPC_ID}&f.sid=-697906427155521722"
        f"&bl=boq_playuiserver_20190903.08_p0&{locale}"
        "&authuser&soc-app=121&soc-platform=1&soc-device=1&_reqid=1065213"
    )
    payload = [[None, [[10, [10, 100]], True, None, _CLUSTER_FIELDS], None, token]]
    envelope = [
        [[_RPC_ID, json.dumps(payload, separators=(",", ":")), None, "generic"]]
    ]
    return request_catalog(url, urlencode({"f.req": json.dumps(envelope)}).encode())


def _catalog(dev_id, lang, country):
    numeric = re.fullmatch(r"[0-9]+", dev_id) is not None
    endpoint = "dev" if numeric else "developer"
    query = urlencode({"id": dev_id, "hl": lang, "gl": country})
    url = f"{PLAY_STORE_BASE_URL}/store/apps/{endpoint}?{query}"
    items, token = _initial_page(request_catalog(url), numeric)
    seen_apps, seen_tokens = set(), set()
    repeated_pages = 0
    while True:
        new_apps = 0
        for item in items:
            app_id = item["appId"]
            if app_id not in seen_apps:
                seen_apps.add(app_id)
                new_apps += 1
                yield item
        if not token:
            return
        repeated_pages = 0 if new_apps else repeated_pages + 1
        if token in seen_tokens or repeated_pages >= _MAX_REPEATED_PAGES:
            raise DeveloperCatalogError(
                "Developer catalog pagination stopped making progress"
            )
        seen_tokens.add(token)
        payload = _continuation_payload(_request_continuation(token, lang, country))
        items, token = _continuation_page(payload, numeric)


def developer_iterator(
    devId: str, lang: str = "en", country: str = "us"
) -> Iterator[Dict[str, Any]]:
    """Yield unique apps for a known developer ID, fetching pages as needed."""
    if not isinstance(devId, str) or not devId.strip():
        raise ValueError("devId must be a non-empty string")
    return _catalog(devId.strip(), lang, country)


def developer(
    devId: str,
    n_hits: int = 60,
    lang: str = "en",
    country: str = "us",
    *,
    full_detail: bool = False,
) -> List[Dict[str, Any]]:
    """Return up to n_hits unique apps for a known developer ID."""
    if type(n_hits) is not int or n_hits < 1:
        raise ValueError("n_hits must be a positive integer")
    items = list(islice(developer_iterator(devId, lang, country), n_hits))
    if full_detail:
        return [app(item["appId"], lang=lang, country=country) for item in items]
    return items
