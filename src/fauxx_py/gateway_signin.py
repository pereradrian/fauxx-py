"""Who may open the dashboard and its API.

A request from this same machine (loopback) is always allowed: the default standalone setup listens on 127.0.0.1
only. Any other request must carry `X-Gateway-Token` equal to the `GATEWAY_TOKEN` environment variable, which a
fronting reverse proxy adds after its own password check; the app has no password of its own. Fails closed: with no
token configured, only loopback gets in (a neighbouring container or a published port never arrives as loopback).
"""
import hmac
import ipaddress
import os

TOKEN = os.environ.get("GATEWAY_TOKEN", "")
HEADER = "x-gateway-token"


def _this_machine(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def came_through_gateway(headers, client_host: str, token: str = "") -> bool:
    if _this_machine(client_host or ""):
        return True
    token = token or TOKEN
    return bool(token) and hmac.compare_digest(str(headers.get(HEADER, "")).encode(), token.encode())
