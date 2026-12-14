"""Tests for the URL check of flare_fetch.py. Run: python3 -m unittest discover -s web-fetch-fallback/scripts"""
import unittest

from flare_fetch import url_block_reason


def resolver(table):
    def resolve(host):
        if host not in table:
            raise OSError("no such host")
        return table[host]
    return resolve


class UrlBlockReason(unittest.TestCase):
    def test_public_https_passes(self):
        self.assertIsNone(url_block_reason("https://example.com/a", resolver({"example.com": ["93.184.215.14"]})))

    def test_public_ip_literal_passes(self):
        self.assertIsNone(url_block_reason("http://1.1.1.1/", resolver({})))

    def test_other_schemes_are_refused(self):
        for url in ("file:///etc/passwd", "ftp://example.com/", "data:text/plain,x", "gopher://x/"):
            self.assertIsNotNone(url_block_reason(url, resolver({})), url)

    def test_private_and_local_ip_literals_are_refused(self):
        for host in ("127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.10.201", "169.254.1.1",
                     "100.64.0.1", "0.0.0.0", "224.0.0.1", "[::1]", "[fe80::1]", "[fd00::1]",
                     "[::ffff:192.168.10.201]"):
            self.assertIsNotNone(url_block_reason(f"http://{host}:8006/", resolver({})), host)

    def test_local_names_are_refused_without_dns(self):
        for host in ("localhost", "a.localhost", "nas.local", "router.lan", "x.internal", "box.home.arpa"):
            self.assertIsNotNone(url_block_reason(f"http://{host}/", resolver({})), host)

    def test_name_resolving_to_private_is_refused(self):
        r = resolver({"pi.example.org": ["192.168.10.203"]})
        self.assertIn("private or local", url_block_reason("https://pi.example.org/", r))

    def test_any_private_address_is_enough(self):
        r = resolver({"mixed.example.org": ["93.184.215.14", "10.0.0.5"]})
        self.assertIsNotNone(url_block_reason("https://mixed.example.org/", r))

    def test_unresolvable_name_is_refused(self):
        self.assertIn("cannot be resolved", url_block_reason("https://nope.example/", resolver({})))


if __name__ == "__main__":
    unittest.main()
