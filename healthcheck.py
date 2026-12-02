"""GET-only health checks; the owner gate secret stays on this app's request."""
import ipaddress
import os
import urllib.request

from config import Settings, bounded_int
from owner_access import OwnerGateSettings


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main() -> int:
    try:
        cfg = Settings.from_env()
        requests = health_requests(cfg, OwnerGateSettings.from_env())
    except ValueError:
        return 1
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    for request in requests:
        try:
            with opener.open(request, timeout=1) as response:
                if response.status != 200:
                    return 1
        except OSError:
            return 1
    return 0


def health_requests(cfg, gate):
    host = os.getenv("PIPECAT_HOST", "10.0.0.30")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("Health target must be a literal local address") from None
    allowed = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
               "100.64.0.0/10", "::1/128", "fc00::/7")
    if not any(address in ipaddress.ip_network(network) for network in allowed):
        raise ValueError("Health target must be a local address")
    port = bounded_int("PIPECAT_PORT", 8186, minimum=1, maximum=65535)
    host = f"[{host}]" if address.version == 6 else host
    headers = {"X-Pipecat-Owner-Gate": gate.secret.decode("ascii")} if gate else {}
    return [
        urllib.request.Request(f"http://{host}:{port}/status", headers=headers),
        urllib.request.Request(cfg.stt_url + "/models"),
        urllib.request.Request(cfg.hub_url + "/models"),
    ]


if __name__ == "__main__":
    raise SystemExit(main())
