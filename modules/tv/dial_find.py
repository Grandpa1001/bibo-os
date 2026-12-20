"""Znajduje biezacy adres DIAL telewizora (porty UPnP zmieniaja sie po restarcie).

    python dial_find.py <ip telewizora>
"""
import re, socket, sys, time
import urllib.request

MSG = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
       'MAN: "ssdp:discover"\r\nMX: 2\r\nST: urn:dial-multiscreen-org:service:dial:1\r\n\r\n')
TV = sys.argv[1] if len(sys.argv) > 1 else ""


def find() -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.settimeout(3)
    s.sendto(MSG.encode(), ("239.255.255.250", 1900))
    locations = []
    end = time.time() + 5
    while time.time() < end:
        try:
            data, addr = s.recvfrom(4096)
        except socket.timeout:
            break
        if addr[0] != TV:
            continue
        m = re.search(r"(?im)^location:\s*(\S+)", data.decode(errors="replace"))
        if m:
            locations.append(m.group(1).strip())
    s.close()
    for loc in dict.fromkeys(locations):
        try:
            with urllib.request.urlopen(loc, timeout=5) as r:
                app_url = r.headers.get("Application-URL")
                if app_url:
                    return app_url.rstrip("/")
        except Exception:
            continue
    return None


if __name__ == "__main__":
    if not TV:
        sys.exit("python dial_find.py <ip telewizora>")
    url = find()
    print(url if url else "")
    sys.exit(0 if url else 1)
