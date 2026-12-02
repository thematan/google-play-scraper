import io
import json
import unittest
from importlib import import_module
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from google_play_scraper import developer, developer_iterator
from google_play_scraper.exceptions import (
    DeveloperCatalogError,
    ExtraHTTPError,
    NotFoundError,
)

MODULE = "google_play_scraper.features.developer"
request_catalog = import_module("google_play_scraper.utils.request").request_catalog


def record(fields):
    row = []
    for path, value in fields.items():
        target = row
        for index in path[:-1]:
            target.extend([None] * max(0, index + 1 - len(target)))
            if target[index] is None:
                target[index] = []
            target = target[index]
        target.extend([None] * max(0, path[-1] + 1 - len(target)))
        target[path[-1]] = value
    return row


def initial_item(app_id, price=0, include_url=True):
    fields = {
        (0, 0): app_id,
        (1, 3, 2): "https://example.com/icon.png",
        (3,): "App " + app_id,
        (4, 0): "4.5",
        (4, 1): 4.5,
        (8, 1, 0, 0): price,
        (13, 1): "A &amp; B<br><b>Next line</b>",
        (14,): "Test Developer",
    }
    if include_url:
        fields[(10, 4, 2)] = "/store/apps/details?id=" + app_id
    return record(fields)


def cluster_item(app_id, price=0):
    return record(
        {
            (1, 1, 0, 3, 2): "https://example.com/icon.png",
            (2,): "App " + app_id,
            (4, 0, 0, 0): "Test Developer",
            (4, 0, 0, 1, 4, 2): "/store/apps/developer?id=Test+Developer",
            (7, 0, 3, 2, 1, 0, 0): price,
            (9, 4, 2): "/store/apps/details?id=" + app_id,
            (12, 0): app_id,
        }
    )


def script(value, key="ds:3"):
    return (
        f"<script>AF_initDataCallback({{key: '{key}', data:{json.dumps(value)},"
        " sideChannel: {}});</script>"
    )


def first_page(rows, token=None, *, named=False):
    if named:
        rows = [[row] for row in rows]
    layout = 22 if named else 21
    return script(
        record({(0, 1, 0, layout): [rows, [None, None, None, [None, token]]]})
    )


def frame(payload, status=None):
    inner = None if payload is None else json.dumps(payload)
    return ")]}'\n\n135\n" + json.dumps(
        [
            ["di", 1],
            ["wrb.fr", "other", "[]"],
            ["wrb.fr", "qnKhOb", inner, None, None, [status]],
        ]
    )


def continuation(rows, token=None, *, named=False):
    layout = 0 if named else 6
    payload = record({(0, layout, 0): rows, (0, layout, 7, 1): token})
    return frame(payload)


def ids(apps):
    return [item["appId"] for item in apps]


class DeveloperTests(unittest.TestCase):
    def mock_catalog(self, *responses):
        return patch(MODULE + ".request_catalog", side_effect=responses)

    def test_numeric_layout_fetches_continuation_with_locale_and_token(self):
        token = "a+b/c=%23"
        with self.mock_catalog(
            first_page([initial_item("one")], token),
            continuation([cluster_item("two")]),
        ) as request:
            self.assertEqual(
                ids(developer("123", lang="fr", country="ca")), ["one", "two"]
            )
        initial_url = urlsplit(request.call_args_list[0][0][0])
        self.assertEqual(initial_url.path, "/store/apps/dev")
        self.assertEqual(
            parse_qs(initial_url.query), {"id": ["123"], "hl": ["fr"], "gl": ["ca"]}
        )
        url, body = request.call_args_list[1][0]
        self.assertEqual(parse_qs(urlsplit(url).query)["gl"], ["ca"])
        rpc, raw, _, label = json.loads(parse_qs(body.decode())["f.req"][0])[0][0]
        self.assertEqual(
            (rpc, label, json.loads(raw)[0][3]), ("qnKhOb", "generic", token)
        )

    def test_named_layout_and_continuation_use_store_identifier(self):
        with self.mock_catalog(
            first_page([initial_item("one")], "next", named=True),
            continuation([cluster_item("two")], named=True),
        ) as request:
            results = developer("Test & Developer")
        self.assertEqual(ids(results), ["one", "two"])
        self.assertEqual(results[1]["developerId"], "Test Developer")
        url = urlsplit(request.call_args_list[0][0][0])
        self.assertEqual(url.path, "/store/apps/developer")
        self.assertEqual(parse_qs(url.query)["id"], ["Test & Developer"])

    def test_falls_back_to_other_layout_on_both_responses(self):
        for dev, use_named in (("123", True), ("Test Developer", False)):
            with self.subTest(dev=dev), self.mock_catalog(
                first_page([initial_item("one")], "next", named=use_named),
                continuation([cluster_item("two")], named=use_named),
            ):
                self.assertEqual(ids(developer(dev)), ["one", "two"])

    def test_deduplicates_across_pages_and_counts_only_unique_apps(self):
        with self.mock_catalog(
            first_page([initial_item("one"), initial_item("one")], "next"),
            continuation([cluster_item("one"), cluster_item("two")], "more"),
            continuation([cluster_item("three")], "later"),
        ) as request:
            self.assertEqual(ids(developer("123", n_hits=3)), ["one", "two", "three"])
        self.assertEqual(request.call_count, 3)

    def test_fallback_layout_with_apps_takes_priority_over_empty_primary(self):
        payload = record(
            {
                (0, 6, 0): [],
                (0, 6, 7, 1): "unused",
                (0, 0, 0): [cluster_item("two")],
            }
        )
        with self.mock_catalog(
            first_page([initial_item("one")], "next"), frame(payload)
        ):
            self.assertEqual(ids(developer("123")), ["one", "two"])

    def test_default_limit_is_sixty(self):
        rows = [initial_item(str(index)) for index in range(61)]
        with self.mock_catalog(first_page(rows, "next")) as request:
            self.assertEqual(len(developer("123")), 60)
        self.assertEqual(request.call_count, 1)

    def test_limit_skips_unneeded_continuation(self):
        with self.mock_catalog(first_page([initial_item("one")], "next")) as request:
            self.assertEqual(ids(developer("123", n_hits=1)), ["one"])
        self.assertEqual(request.call_count, 1)

    def test_iterator_is_lazy_and_returns_same_order_as_list(self):
        first = first_page([initial_item("one")], "next")
        second = continuation([cluster_item("two"), cluster_item("one")])
        with self.mock_catalog(first, second) as request:
            iterator = developer_iterator("123")
            request.assert_not_called()
            self.assertEqual(next(iterator)["appId"], "one")
            self.assertEqual(request.call_count, 1)
            self.assertEqual(ids(iterator), ["two"])
        with self.mock_catalog(first, second):
            self.assertEqual(ids(developer("123")), ["one", "two"])

    def test_iterator_can_close_before_fetching_continuation(self):
        with self.mock_catalog(first_page([initial_item("one")], "next")) as request:
            iterator = developer_iterator("123")
            next(iterator)
            iterator.close()
        self.assertEqual(request.call_count, 1)

    def test_valid_empty_catalogs(self):
        for body in (first_page([]), first_page([], named=True), script([[]])):
            with self.subTest(body=body), self.mock_catalog(body) as request:
                self.assertEqual(developer("123"), [])
            self.assertEqual(request.call_count, 1)

    def test_empty_page_with_token_can_continue(self):
        with self.mock_catalog(
            first_page([], "next"),
            continuation([], "more"),
            continuation([cluster_item("one")]),
        ):
            self.assertEqual(ids(developer("123")), ["one"])

    def test_null_payload_with_status_five_marks_end(self):
        with self.mock_catalog(
            first_page([initial_item("one")], "next"), frame(None, 5)
        ):
            self.assertEqual(ids(developer("123")), ["one"])

    def test_malformed_initial_page_is_not_an_empty_catalog(self):
        malformed = (
            "<html>unexpected content</html>",
            script(None),
            script(record({(0, 1, 0, 21): "wrong layout"})),
            first_page([], 123),
            script([]) + script([]),
            script("broken").replace('"broken"', "{broken"),
        )
        for html in malformed:
            with self.subTest(html=html), self.mock_catalog(html):
                with self.assertRaises(DeveloperCatalogError):
                    developer("123")

    def test_missing_required_field_identifies_field(self):
        with self.mock_catalog(first_page([initial_item("one", include_url=False)])):
            with self.assertRaisesRegex(DeveloperCatalogError, "url"):
                developer("123")

    def test_unrelated_script_block_does_not_prevent_parsing(self):
        html = script("broken", key="ds:2").replace('"broken"', "{broken")
        with self.mock_catalog(html + first_page([initial_item("one")])):
            self.assertEqual(ids(developer("123")), ["one"])

    def test_malformed_continuation_fails_instead_of_returning_partial_list(self):
        for malformed in (
            "invalid",
            frame([[None]]),
            frame(None, 7),
            continuation([cluster_item("two")], 123),
        ):
            with self.subTest(malformed=malformed), self.mock_catalog(
                first_page([initial_item("one")], "next"), malformed
            ):
                with self.assertRaises(DeveloperCatalogError):
                    developer("123")

    def test_iterator_exposes_continuation_error_after_yielding_first_page(self):
        with self.mock_catalog(first_page([initial_item("one")], "next"), "invalid"):
            iterator = developer_iterator("123")
            self.assertEqual(next(iterator)["appId"], "one")
            with self.assertRaises(DeveloperCatalogError):
                next(iterator)

    def test_repeated_continuation_token_fails_before_requesting_it_again(self):
        with self.mock_catalog(
            first_page([initial_item("one")], "next"),
            continuation([cluster_item("two")], "next"),
        ) as request:
            with self.assertRaisesRegex(DeveloperCatalogError, "progress"):
                developer("123")
        self.assertEqual(request.call_count, 2)

    def test_repeated_items_with_fresh_tokens_are_bounded(self):
        with self.mock_catalog(
            first_page([initial_item("one")], "first"),
            *(continuation([cluster_item("one")], str(index)) for index in range(3)),
        ) as request:
            with self.assertRaisesRegex(DeveloperCatalogError, "progress"):
                developer("123")
        self.assertEqual(request.call_count, 4)

    def test_price_defaults_and_summary_conversion_match_typescript(self):
        with self.mock_catalog(
            first_page(
                [initial_item("unknown", None), initial_item("sale", 0)], "next"
            ),
            continuation(
                [cluster_item("default", None), cluster_item("paid", 1_234_567)]
            ),
        ):
            results = developer("123")
        self.assertEqual([app["free"] for app in results], [False, True, True, False])
        self.assertEqual([app["price"] for app in results], [0, 0, 0, 1.234567])
        self.assertEqual(results[0]["summaryHTML"], "A &amp; B<br><b>Next line</b>")
        self.assertEqual(results[0]["summary"], "A & B\nNext line")

    def test_full_details_are_looked_up_once_for_each_unique_app(self):
        with self.mock_catalog(
            first_page([initial_item("one"), initial_item("one")])
        ), patch(MODULE + ".app", return_value={"full": True}) as detail:
            self.assertEqual(
                developer("123", lang="fr", country="ca", full_detail=True),
                [{"full": True}],
            )
        detail.assert_called_once_with("one", lang="fr", country="ca")

    def test_invalid_inputs_fail_before_a_request(self):
        with self.mock_catalog() as request:
            for invalid in ("", " ", None, 123):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    developer_iterator(invalid)
            for invalid in (0, -1, True, 1.5):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    developer("123", n_hits=invalid)
        request.assert_not_called()

    def test_initial_http_failure_is_not_retried_as_app_search(self):
        for error in (NotFoundError("404"), ExtraHTTPError("429"), URLError("offline")):
            with self.subTest(error=error), self.mock_catalog(error) as request:
                with self.assertRaises(type(error)):
                    developer("123")
            self.assertEqual(request.call_count, 1)

    def test_continuation_http_failure_is_not_a_complete_catalog(self):
        with self.mock_catalog(
            first_page([initial_item("one")], "next"), ExtraHTTPError("429")
        ):
            with self.assertRaises(ExtraHTTPError):
                developer("123")


class DeveloperTransportTests(unittest.TestCase):
    @patch("google_play_scraper.utils.request.urlopen")
    def test_uses_timeout_verified_tls_and_form_encoding(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"body"
        urlopen.return_value = response
        self.assertEqual(request_catalog("https://example.com", b"f.req=1"), "body")
        request = urlopen.call_args[0][0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.data, b"f.req=1")
        self.assertTrue(
            request.get_header("Content-type").startswith(
                "application/x-www-form-urlencoded"
            )
        )
        self.assertEqual(urlopen.call_args[1]["timeout"], 15)
        self.assertTrue(urlopen.call_args[1]["context"].check_hostname)
        response.__exit__.assert_called_once()

    @patch("google_play_scraper.utils.request.urlopen")
    def test_only_404_maps_to_not_found(self, urlopen):
        for status, expected in [
            (404, NotFoundError),
            (403, ExtraHTTPError),
            (429, ExtraHTTPError),
            (503, ExtraHTTPError),
        ]:
            with self.subTest(status=status):
                body = io.BytesIO()
                urlopen.side_effect = HTTPError(
                    "https://example.com", status, "", {}, body
                )
                with self.assertRaisesRegex(expected, str(status)):
                    request_catalog("https://example.com")
                self.assertTrue(body.closed)


if __name__ == "__main__":
    unittest.main()
