"""Public-only HTTP/HTTPS proxy shared by isolated plugin runtimes."""
import ipaddress
import selectors
import socket
import socketserver
from urllib.parse import urlsplit


def relay(first, second):
    with selectors.DefaultSelector() as selected:
        selected.register(first, selectors.EVENT_READ, second)
        selected.register(second, selectors.EVENT_READ, first)
        while events := selected.select(timeout=20):
            for key, _ in events:
                chunk = key.fileobj.recv(65536)
                if not chunk:
                    return
                key.data.sendall(chunk)


class Proxy(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(12)
        data = b''
        try:
            while b'\r\n\r\n' not in data and len(data) < 8192:
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                data += chunk
            header, rest = data.split(b'\r\n\r\n', 1)
            method, address, _ = header.split(b'\r\n', 1)[0].decode('ascii').split()
            parsed = urlsplit('//' + address if method == 'CONNECT' else address)
            if not parsed.hostname or parsed.username or (method != 'CONNECT' and parsed.scheme != 'http'):
                raise ValueError('只允许公网 HTTP/HTTPS')
            port = parsed.port or (443 if method == 'CONNECT' else 80)
            addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
                raise ValueError('目标不是公网')
            with socket.create_connection((addresses[0][4][0], port), timeout=8) as upstream:
                if method == 'CONNECT':
                    self.request.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                else:
                    first, lines = header.split(b'\r\n', 1)
                    version = first.rsplit(b' ', 1)[1]
                    path = (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
                    upstream.sendall(method.encode() + b' ' + path.encode() + b' ' + version + b'\r\n' + lines + b'\r\n\r\n')
                if rest:
                    upstream.sendall(rest)
                relay(self.request, upstream)
        except (OSError, UnicodeError, ValueError):
            return


class Bridge(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
            upstream.connect('/input/proxy.sock')
            relay(self.request, upstream)
