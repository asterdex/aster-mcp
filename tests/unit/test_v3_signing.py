"""Regression test: the signed param string must equal the transmitted params.

The Aster v3 exchange verifies the EIP-712 signature over the exact param
string it receives, in received order. So the string signed at the client must
be byte-identical to the ordered params actually handed to requests.
"""

import aster_mcp.v3_client as v3
from aster_mcp.v3_client import AsterClientV3


class _FakeResponse:
    status_code = 200
    text = "{}"

    def json(self):
        return {"ok": True}


class _FakeSession:
    def __init__(self):
        self.headers = {}
        self.captured = []

    def get(self, url, params=None, timeout=None):
        self.captured.append(("GET", url, params))
        return _FakeResponse()

    def request(self, method, url, data=None, timeout=None, **kwargs):
        self.captured.append((method, url, data))
        return _FakeResponse()


def _as_items(transmitted):
    """Normalise captured params to a list of (key, value) tuples."""
    if isinstance(transmitted, dict):
        return list(transmitted.items())
    return list(transmitted)


def test_signed_string_matches_transmitted_params(monkeypatch):
    client = AsterClientV3(
        user="0x" + "aa" * 20,
        signer="0x" + "bb" * 20,
        private_key="0x" + "11" * 32,
    )
    fake = _FakeSession()
    client.session = fake

    signed_strings = []
    real_params_to_str = v3._params_to_str

    def spy(params):
        s = real_params_to_str(params)
        signed_strings.append(s)
        return s

    monkeypatch.setattr(v3, "_params_to_str", spy)

    client.get_account_info()

    assert len(fake.captured) == 1
    _method, _url, transmitted = fake.captured[0]
    items = _as_items(transmitted)
    keys = [k for k, _v in items]

    # (a) auth params present, no timestamp
    assert "user" in keys
    assert "signer" in keys
    assert "nonce" in keys
    assert "signature" in keys
    assert "timestamp" not in keys

    values = dict(items)

    # (b) nonce is a 16-digit microsecond value
    nonce = values["nonce"]
    assert isinstance(nonce, str)
    assert nonce.isdigit()
    assert len(nonce) == 16

    # (c) KEY ASSERTION: the string reconstructed from the transmitted params,
    # in transmitted order and excluding "signature", equals the signed string.
    assert len(signed_strings) == 1
    reconstructed = "&".join(
        f"{k}={v}" for k, v in items if k != "signature"
    )
    assert reconstructed == signed_strings[0]

    # (d) signature is bare hex (no 0x prefix)
    assert not values["signature"].startswith("0x")
