"""Rewrite only fake-owned GitHub origins, preserving resource suffixes."""

import pytest

from doubleagent.github.service import _rewrite


@pytest.mark.parametrize(
    "url",
    [
        "https://api.github.com.example.test/repos/acme/widgets",
        "https://github.com.example.test/acme/widgets",
        "https://api.github.com@external.example.test/repos/acme/widgets",
        "https://github.com@external.example.test/acme/widgets",
        "https://external.example.test/?url=https://api.github.com/repos/acme/widgets",
        "https://external.example.test/https://github.com/acme/widgets",
    ],
)
def test_external_urls_are_not_rewritten(url):
    assert _rewrite({"links": [url]}, "https://fake.example.test") == {"links": [url]}


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://api.github.com/repos/acme/widgets?ref=main#readme", "https://fake.example.test/api/v3/repos/acme/widgets?ref=main#readme"),
        ("https://github.com/acme/widgets?tab=readme#readme", "https://fake.example.test/acme/widgets?tab=readme#readme"),
        ("https://api.github.com", "https://fake.example.test/api/v3"),
        ("https://uploads.github.com/repos/acme/widgets/releases/1/assets{?name,label}", "https://fake.example.test/api/uploads/repos/acme/widgets/releases/1/assets{?name,label}"),
        ("https://github.com", "https://fake.example.test"),
        ("https://api.github.com?x=1#top", "https://fake.example.test/api/v3?x=1#top"),
    ],
)
def test_owned_urls_preserve_path_query_and_fragment(url, expected):
    assert _rewrite(url, "https://fake.example.test") == expected
