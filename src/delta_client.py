"""
Delta Exchange India REST API client.

Base URL: https://api.india.delta.exchange
Auth: HMAC-SHA256 signature on method + timestamp + path + body
"""

import hashlib
import hmac
import json
import time
import requests
from typing import Optional

from .logger import get_logger

logger = get_logger(__name__)

BASE_URL = "https://api.india.delta.exchange"


class DeltaAPIError(Exception):
    def __init__(self, status_code: int, error: str, message: str = ""):
        self.status_code = status_code
        self.error = error
        self.message = message
        super().__init__(f"[{status_code}] {error}: {message}")


class DeltaClient:
    """
    Thin wrapper around Delta Exchange India v2 REST API.

    All private endpoints require api_key + api_secret from your
    Delta Exchange India account (Settings → API Keys).
    """

    def __init__(self, api_key: str, api_secret: str, dry_run: bool = True):
        self.api_key = api_key
        self.api_secret = api_secret
        self.dry_run = dry_run
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
        })
        if dry_run:
            logger.info("DeltaClient initialised in DRY RUN mode — no real orders will be placed")

    # ------------------------------------------------------------------ #
    #  Auth                                                                #
    # ------------------------------------------------------------------ #

    def _sign(self, method: str, path: str, body: str = "") -> dict:
        """Generate HMAC-SHA256 signature as required by Delta Exchange."""
        timestamp = str(int(time.time()))
        message = method.upper() + timestamp + path + body
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return {
            "api-key": self.api_key,
            "timestamp": timestamp,
            "signature": signature,
        }

    def _request(self, method: str, path: str, params: dict = None,
                 body: dict = None) -> dict:
        body_str = json.dumps(body) if body else ""
        auth_headers = self._sign(method, path, body_str)

        url = BASE_URL + path
        try:
            resp = self.session.request(
                method=method,
                url=url,
                params=params,
                data=body_str if body_str else None,
                headers=auth_headers,
                timeout=10,
            )
        except requests.RequestException as exc:
            logger.error("HTTP request failed: %s", exc)
            raise

        try:
            data = resp.json()
        except ValueError:
            raise DeltaAPIError(resp.status_code, "ParseError", resp.text)

        if not data.get("success", False):
            raise DeltaAPIError(
                resp.status_code,
                data.get("error", "UnknownError"),
                data.get("message", ""),
            )

        return data.get("result", data)

    # ------------------------------------------------------------------ #
    #  Public endpoints (no auth needed)                                   #
    # ------------------------------------------------------------------ #

    def get_ticker(self, symbol: str) -> dict:
        """
        Get live ticker including funding_rate, mark_price, spot_price.
        GET /v2/tickers/{symbol}
        """
        result = self._request("GET", f"/v2/tickers/{symbol}")
        # Normalise: API returns a list for some endpoints
        if isinstance(result, list):
            result = result[0]
        logger.debug("Ticker | %s | funding=%.6f | mark=%.2f",
                     symbol,
                     float(result.get("funding_rate", 0)),
                     float(result.get("mark_price", 0)))
        return result

    def get_funding_rate_history(self, symbol: str, days: int = 7) -> list[dict]:
        """
        Fetch historical OHLC candles for funding rate analysis.
        GET /v2/history/candles?symbol={symbol}&resolution=480&count={count}
        resolution=480 = 8-hour candles, matching funding windows
        """
        count = days * 3  # 3 funding windows per day
        result = self._request("GET", "/v2/history/candles", params={
            "symbol": symbol,
            "resolution": "480",
            "count": str(count),
        })
        return result if isinstance(result, list) else []

    def get_products(self, product_type: str = "perpetual_futures") -> list[dict]:
        """List all products. Useful for discovering available perp contracts."""
        return self._request("GET", "/v2/products", params={
            "contract_types": product_type,
        })

    def get_orderbook(self, symbol: str, depth: int = 5) -> dict:
        """L2 orderbook for slippage estimation."""
        return self._request("GET", f"/v2/orderbook/{symbol}", params={"depth": depth})

    # ------------------------------------------------------------------ #
    #  Private endpoints                                                   #
    # ------------------------------------------------------------------ #

    def get_wallet_balance(self) -> dict:
        """
        GET /v2/wallet/balances
        Returns INR balance (settling asset for Delta India perps).
        """
        wallets = self._request("GET", "/v2/wallet/balances")
        # Find the INR wallet
        if isinstance(wallets, list):
            for w in wallets:
                if w.get("asset", {}).get("symbol") == "INR":
                    logger.debug("Wallet balance INR: %.2f", float(w.get("balance", 0)))
                    return w
        return wallets

    def get_position(self, symbol: str) -> dict:
        """
        GET /v2/positions?product_symbol={symbol}
        Returns current open position including margin_used_fraction.
        """
        result = self._request("GET", "/v2/positions", params={"product_symbol": symbol})
        if isinstance(result, list) and result:
            return result[0]
        return result or {}

    def place_order(self, product_symbol: str, size: float, side: str,
                    order_type: str = "limit", limit_price: Optional[float] = None,
                    reduce_only: bool = False) -> dict:
        """
        POST /v2/orders
        side: "buy" | "sell"
        order_type: "limit" | "market"
        """
        # Resolve product_id from symbol (required by Orders API)
        product_id = self._get_product_id(product_symbol)

        payload = {
            "product_id": product_id,
            "size": round(size, 6),
            "side": side,
            "order_type": order_type,
            "reduce_only": reduce_only,
        }
        if order_type == "limit" and limit_price is not None:
            payload["limit_price"] = str(round(limit_price, 2))

        if self.dry_run:
            logger.info("[DRY RUN] Would place order: %s", payload)
            return {"id": "DRY_RUN_ORDER_ID", "dry_run": True, **payload}

        result = self._request("POST", "/v2/orders", body=payload)
        logger.info("Order placed | id=%s | %s %s %.6f @ %s",
                    result.get("id"), side, product_symbol, size,
                    limit_price or "MARKET")
        return result

    def cancel_order(self, order_id: str, product_id: int) -> dict:
        """DELETE /v2/orders/{order_id}"""
        if self.dry_run:
            logger.info("[DRY RUN] Would cancel order %s", order_id)
            return {"cancelled": True}
        return self._request("DELETE", f"/v2/orders/{order_id}",
                              body={"product_id": product_id})

    def get_leverage(self, product_symbol: str) -> float:
        """GET /v2/orders/leverage?product_symbol={symbol}"""
        result = self._request("GET", "/v2/orders/leverage",
                               params={"product_symbol": product_symbol})
        return float(result.get("leverage", 1))

    def set_leverage(self, product_symbol: str, leverage: float) -> dict:
        """PUT /v2/orders/leverage"""
        product_id = self._get_product_id(product_symbol)
        if self.dry_run:
            logger.info("[DRY RUN] Would set leverage %.1f× for %s", leverage, product_symbol)
            return {}
        return self._request("PUT", "/v2/orders/leverage", body={
            "product_id": product_id,
            "leverage": str(leverage),
        })

    # ------------------------------------------------------------------ #
    #  Helpers                                                             #
    # ------------------------------------------------------------------ #

    _product_cache: dict[str, int] = {}

    def _get_product_id(self, symbol: str) -> int:
        if symbol in self._product_cache:
            return self._product_cache[symbol]
        ticker = self._request("GET", f"/v2/tickers/{symbol}")
        if isinstance(ticker, list):
            ticker = ticker[0]
        pid = int(ticker["product_id"])
        self._product_cache[symbol] = pid
        return pid

    def estimate_slippage(self, symbol: str, size_btc: float, side: str) -> float:
        """
        Simple slippage estimate from L2 orderbook.
        Returns estimated fill price deviation from mid (as fraction).
        """
        book = self.get_orderbook(symbol, depth=10)
        levels = book.get("sell" if side == "buy" else "buy", [])
        remaining = size_btc
        cost = 0.0
        for price, qty in levels:
            fill = min(remaining, float(qty))
            cost += fill * float(price)
            remaining -= fill
            if remaining <= 0:
                break
        if remaining > 0:
            logger.warning("Orderbook too thin to fill %.6f BTC", size_btc)
        mid = (float(book["sell"][0][0]) + float(book["buy"][0][0])) / 2
        avg_fill = cost / (size_btc - remaining) if size_btc > remaining else mid
        return abs(avg_fill - mid) / mid
