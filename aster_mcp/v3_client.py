"""
Aster FAPI v3 client (EIP-712 key signature)

Used to talk to the Aster professional API (aster-finance-futures-api-v3_CN),
signing with EIP-712 structured data.
Auth parameters: user (main account wallet address), signer (API wallet address),
nonce (microsecond timestamp), signature.

Reference: https://github.com/asterdex/api-docs/blob/master/aster-finance-futures-api-v3_CN.md
"""

import time
import requests
from typing import Any, Dict, List, Optional

# EIP-712 signature dependency, optional install
try:
    from eth_account.messages import encode_typed_data
    from eth_account import Account
    _HAS_ETH_ACCOUNT = True
except ImportError:
    _HAS_ETH_ACCOUNT = False

# EIP-712 domain configuration (matches the Aster v3 docs)
EIP712_DOMAIN = {
    "name": "AsterSignTransaction",
    "version": "1",
    "chainId": 1666,
    "verifyingContract": "0x0000000000000000000000000000000000000000",
}


def _params_to_str(params: Dict[str, Any]) -> str:
    """Build the param string in dict insertion order.

    NOT sorted on purpose: the exchange verifies the signature over the exact
    param string it receives, in received order, so the signed string must
    match the transmitted params byte for byte (insertion order is preserved
    by requests for both params= and data=).
    """
    return "&".join(f"{k}={v}" for k, v in params.items())


class AsterClientV3:
    """Aster FAPI v3 client (EIP-712 key signature)"""

    def __init__(
        self,
        user: str,
        signer: str,
        private_key: str,
        base_url: str = "https://fapi.asterdex.com",
    ) -> None:
        if not _HAS_ETH_ACCOUNT:
            raise RuntimeError(
                "aster-mcp v3 auth requires eth_account, install it with: pip install eth-account"
            )
        self.user = user.strip()
        self.signer = signer.strip()
        self._private_key = private_key.strip()
        if self._private_key and not self._private_key.startswith("0x"):
            self._private_key = "0x" + self._private_key
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "aster-mcp/0.1.0",
        })
        self._last_nonce_ms = 0
        self._nonce_seq = 0

    def _next_nonce(self) -> int:
        now_ms = int(time.time() * 1000)
        if now_ms == self._last_nonce_ms:
            self._nonce_seq += 1
        else:
            self._last_nonce_ms = now_ms
            self._nonce_seq = 0
        # FIX: nonce must be a microsecond timestamp (spec: valid within
        # +/-60s of server time). Was now_ms * 1_000_000 (nanoseconds),
        # which the exchange rejects as "Signature check failed".
        return now_ms * 1_000 + self._nonce_seq

    def _sign_eip712(self, params: Dict[str, Any]) -> str:
        """EIP-712 signature: stringify params, add nonce/user/signer, produce signature

        FIX: mutates `params` in place so that user/signer/nonce are actually
        TRANSMITTED with the request (the exchange verifies the signature over
        the received parameters, so anything signed must also be sent).
        """
        params["nonce"] = str(self._next_nonce())
        params["user"] = self.user
        params["signer"] = self.signer
        param_str = _params_to_str(params)

        typed_data = {
            "types": {
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "version", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                    {"name": "verifyingContract", "type": "address"},
                ],
                "Message": [{"name": "msg", "type": "string"}],
            },
            "primaryType": "Message",
            "domain": EIP712_DOMAIN,
            "message": {"msg": param_str},
        }
        message = encode_typed_data(full_message=typed_data)
        signed = Account.sign_message(message, private_key=self._private_key)
        return signed.signature.hex()

    def _request(
        self,
        method: str,
        endpoint: str,
        signed: bool = False,
        params: Optional[Dict[str, Any]] = None,
    ) -> Any:
        url = f"{self.base_url}{endpoint}"
        params = dict(params or {})
        if signed:
            # FIX: sign directly on `params` so the auth params travel with the request
            params["signature"] = self._sign_eip712(params)
            # Freeze the exact signed order into a list of tuples so what is
            # transmitted is provably identical to what was signed.
            payload: Any = list(params.items())
        else:
            payload = params

        method = method.upper()
        if method == "GET":
            resp = self.session.get(url, params=payload, timeout=30)
        elif method in ("POST", "PUT", "DELETE"):
            resp = self.session.request(
                method, url, data=payload, timeout=30
            )
        else:
            raise ValueError(f"Unsupported method: {method}")
        if resp.status_code >= 400:
            # FIX: surface the exchange error body instead of a bare
            # "400 Bad Request" (the body carries codes like -1000 / -5050).
            raise RuntimeError(
                f"Aster API {resp.status_code} on {method} {endpoint}: "
                f"{resp.text[:500]}"
            )
        return resp.json()

    # ---------- public market data (v3 paths) ----------
    def ping(self) -> Dict:
        return self._request("GET", "/fapi/v3/ping")

    def get_server_time(self) -> Dict:
        return self._request("GET", "/fapi/v3/time")

    def get_exchange_info(self, symbol: Optional[str] = None) -> Dict:
        params = {}
        if symbol:
            params["symbol"] = symbol
        return self._request("GET", "/fapi/v3/exchangeInfo", params=params)

    def get_order_book(self, symbol: str, limit: int = 100) -> Dict:
        return self._request("GET", "/fapi/v3/depth", params={"symbol": symbol, "limit": limit})

    def get_klines(
        self,
        symbol: str,
        interval: str,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = 500,
    ) -> List[List]:
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        return self._request("GET", "/fapi/v3/klines", params=params)

    def get_premium_index(self, symbol: Optional[str] = None) -> Any:
        params = {}
        if symbol:
            params["symbol"] = symbol
        return self._request("GET", "/fapi/v3/premiumIndex", params=params)

    def get_funding_rate(
        self,
        symbol: Optional[str] = None,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = 100,
    ) -> Any:
        params = {"limit": limit}
        if symbol:
            params["symbol"] = symbol
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        return self._request("GET", "/fapi/v3/fundingRate", params=params)

    def get_24hr_ticker(self, symbol: Optional[str] = None) -> Any:
        params = {}
        if symbol:
            params["symbol"] = symbol
        return self._request("GET", "/fapi/v3/ticker/24hr", params=params)

    def get_symbol_price(self, symbol: Optional[str] = None) -> Any:
        params = {}
        if symbol:
            params["symbol"] = symbol
        return self._request("GET", "/fapi/v3/ticker/price", params=params)

    def get_funding_info(self, symbol: Optional[str] = None) -> Any:
        params = {}
        if symbol:
            params["symbol"] = symbol
        return self._request("GET", "/fapi/v3/fundingInfo", params=params)

    # ---------- account (requires signature) ----------
    def get_account_balance(self, recv_window: Optional[int] = None) -> Any:
        params = {}
        if recv_window is not None:
            params["recvWindow"] = recv_window
        return self._request("GET", "/fapi/v3/balance", signed=True, params=params)

    def get_account_info(self, recv_window: Optional[int] = None) -> Any:
        params = {}
        if recv_window is not None:
            params["recvWindow"] = recv_window
        return self._request("GET", "/fapi/v3/account", signed=True, params=params)

    def get_position_risk(self, symbol: Optional[str] = None, recv_window: Optional[int] = None) -> Any:
        params = {}
        if symbol:
            params["symbol"] = symbol
        if recv_window is not None:
            params["recvWindow"] = recv_window
        return self._request("GET", "/fapi/v3/positionRisk", signed=True, params=params)

    def get_account_v4(self, recv_window: Optional[int] = None) -> Any:
        """FIX: there is no /fapi/v4/account in the V3 API. Alias to v3 /account
        so the get_account_v4 tool works on v3 accounts."""
        return self.get_account_info(recv_window=recv_window)

    def get_income(
        self,
        symbol: Optional[str] = None,
        income_type: Optional[str] = None,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = 100,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {"limit": limit}
        if symbol:
            params["symbol"] = symbol
        if income_type:
            params["incomeType"] = income_type
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        if recv_window is not None:
            params["recvWindow"] = recv_window
        return self._request("GET", "/fapi/v3/income", signed=True, params=params)

    def get_commission_rate(self, symbol: str, recv_window: Optional[int] = None) -> Any:
        params = {"symbol": symbol}
        if recv_window is not None:
            params["recvWindow"] = recv_window
        return self._request("GET", "/fapi/v3/commissionRate", signed=True, params=params)

    def get_leverage_bracket(
        self,
        symbol: Optional[str] = None,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {}
        if symbol:
            params["symbol"] = symbol
        if recv_window is not None:
            params["recvWindow"] = recv_window
        return self._request("GET", "/fapi/v3/leverageBracket", signed=True, params=params)

    # ---------- trading (requires signature) ----------
    def create_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float,
        price: Optional[float] = None,
        stop_price: Optional[float] = None,
        time_in_force: str = "GTC",
        reduce_only: bool = False,
        new_client_order_id: Optional[str] = None,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": order_type.upper(),
            "quantity": str(quantity),
            "timeInForce": time_in_force,
            "reduceOnly": str(reduce_only).lower(),
        }
        if price is not None:
            params["price"] = str(price)
        if stop_price is not None:
            params["stopPrice"] = str(stop_price)
        if new_client_order_id:
            params["newClientOrderId"] = new_client_order_id
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("POST", "/fapi/v3/order", signed=True, params=params)

    def cancel_order(
        self,
        symbol: str,
        order_id: Optional[int] = None,
        orig_client_order_id: Optional[str] = None,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {"symbol": symbol}
        if order_id is not None:
            params["orderId"] = str(order_id)
        if orig_client_order_id:
            params["origClientOrderId"] = orig_client_order_id
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("DELETE", "/fapi/v3/order", signed=True, params=params)

    def cancel_all_orders(self, symbol: str, recv_window: Optional[int] = None) -> Any:
        params = {"symbol": symbol}
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("DELETE", "/fapi/v3/allOpenOrders", signed=True, params=params)

    def get_order(
        self,
        symbol: str,
        order_id: Optional[int] = None,
        orig_client_order_id: Optional[str] = None,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {"symbol": symbol}
        if order_id is not None:
            params["orderId"] = str(order_id)
        if orig_client_order_id:
            params["origClientOrderId"] = orig_client_order_id
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("GET", "/fapi/v3/order", signed=True, params=params)

    def get_open_orders(self, symbol: Optional[str] = None, recv_window: Optional[int] = None) -> Any:
        params = {}
        if symbol:
            params["symbol"] = symbol
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("GET", "/fapi/v3/openOrders", signed=True, params=params)

    def get_all_orders(
        self,
        symbol: str,
        order_id: Optional[int] = None,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = 500,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {"symbol": symbol, "limit": str(limit)}
        if order_id is not None:
            params["orderId"] = str(order_id)
        if start_time is not None:
            params["startTime"] = str(start_time)
        if end_time is not None:
            params["endTime"] = str(end_time)
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("GET", "/fapi/v3/allOrders", signed=True, params=params)

    def get_user_trades(
        self,
        symbol: str,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        from_id: Optional[int] = None,
        limit: int = 500,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {"symbol": symbol, "limit": str(limit)}
        if start_time is not None:
            params["startTime"] = str(start_time)
        if end_time is not None:
            params["endTime"] = str(end_time)
        if from_id is not None:
            params["fromId"] = str(from_id)
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("GET", "/fapi/v3/userTrades", signed=True, params=params)

    def change_leverage(self, symbol: str, leverage: int, recv_window: Optional[int] = None) -> Any:
        params = {"symbol": symbol, "leverage": str(leverage)}
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("POST", "/fapi/v3/leverage", signed=True, params=params)

    def change_margin_type(
        self,
        symbol: str,
        margin_type: str,
        recv_window: Optional[int] = None,
    ) -> Any:
        params = {"symbol": symbol, "marginType": margin_type.upper()}
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("POST", "/fapi/v3/marginType", signed=True, params=params)

    def asset_transfer(
        self,
        asset: str,
        amount: float,
        kind_type: str,
        client_tran_id: str,
        recv_window: Optional[int] = None,
    ) -> Any:
        """kindType: FUTURE_SPOT (futures to spot), SPOT_FUTURE (spot to futures)"""
        params = {
            "asset": asset,
            "amount": str(amount),
            "kindType": kind_type,
            "clientTranId": client_tran_id,
        }
        if recv_window is not None:
            params["recvWindow"] = str(recv_window)
        return self._request("POST", "/fapi/v3/asset/wallet/transfer", signed=True, params=params)
