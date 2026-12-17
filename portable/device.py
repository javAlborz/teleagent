"""Short-lived profile download for a fresh Linphone installation."""
import http.server
import json
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree as ET

from inventory import check


def profile(address, password):
    proxy = f'sip:{address}:5061;transport=tls'
    sections = {
        'proxy_0': {'reg_proxy': proxy, 'reg_identity': f'sip:1001@{address}',
                    'reg_route': proxy, 'reg_sendregister': '1', 'reg_expires': '120'},
        'auth_info_0': {'username': '1001', 'userid': '1001', 'domain': address,
                        'passwd': password},
        'sip': {'default_proxy': '0', 'media_encryption': 'srtp', 'media_encryption_mandatory': '1'},
    }
    doc = ET.Element('config', xmlns='http://www.linphone.org/xsds/lpconfig.xsd')
    for section, mapping in sections.items():
        node = ET.SubElement(doc, 'section', name=section)
        for key, value in mapping.items():
            ET.SubElement(node, 'entry', name=key, overwrite='true').text = value
    return ET.tostring(doc, encoding='utf-8', xml_declaration=True)


def handler(token, xml, deadline):
    class Download(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if (self.server.used or time.monotonic() >= deadline or
                    not secrets.compare_digest(self.path.encode(), token.encode())):
                self.send_error(404)
                return
            self.server.used = True
            self.send_response(200)
            self.send_header('Content-Type', 'application/xml')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(xml)))
            self.end_headers()
            self.wfile.write(xml)

    return Download


class Https(http.server.HTTPServer):
    used = False

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(4)
        try:
            return self.context.wrap_socket(client, server_side=True), address
        except Exception:
            client.close()
            raise

    def handle_error(self, *args):
        pass


def tls_identity(address, cert, key):
    status = json.loads(subprocess.check_output(['tailscale', 'status', '--json']))['Self']
    name = status['DNSName'].rstrip('.')
    check(address in status['TailscaleIPs'] and re.fullmatch('[a-z0-9.-]+[.]ts[.]net', name))
    subprocess.run(['tailscale', 'cert', '--cert-file', cert, '--key-file', key, name],
                   check=True, stdout=subprocess.DEVNULL)
    return name


def add(address, password, *, phone_name=None):
    check(sys.stdout.isatty() and address != '127.0.0.1')
    with tempfile.TemporaryDirectory() as temp:
        cert, key = Path(temp) / 'cert.pem', Path(temp) / 'key.pem'
        name = tls_identity(address, cert, key)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
    token = '/' + secrets.token_urlsafe(32) + '.xml'
    deadline = time.monotonic() + 180
    with Https((address, 9444), handler(token, profile(phone_name or name, password), deadline)) as server:
        server.context = tls
        server.timeout = 1
        print('Scan in a fresh Linphone profile within three minutes.')
        subprocess.run(['qrencode', '-t', 'ANSIUTF8'], check=True,
                       input=f'https://{name}:9444{token}'.encode())
        while not server.used and time.monotonic() < deadline:
            server.handle_request()
        check(server.used)
