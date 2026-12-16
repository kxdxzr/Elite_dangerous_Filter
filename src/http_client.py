"""Buffered requests; request_control owns Spansh pacing and retries."""
import gzip
import json
import urllib.request

import request_control


def fetch(request, consume, *, timeout, opener=None):
    """Keep opening, reading, decoding and closing inside a single paced attempt."""
    url = request if isinstance(request, str) else request.full_url
    open_url = opener or urllib.request.urlopen

    def operation():
        with open_url(request, timeout=timeout) as response:
            return consume(response)
    return request_control.request(url, operation)


def read_bytes(request, *, timeout, limit, opener=None):
    # Caller validates the extra byte and supplies a source-specific error.
    return fetch(request, lambda response: response.read(limit + 1),
                 timeout=timeout, opener=opener)


def request_json(url, payload=None, timeout=60, compressed=None, *, pages=None):
    if compressed is None:
        compressed = url.startswith('https://spansh.co.uk/api/')
    headers = {'User-Agent': 'elite-filter/1.0'}
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload).encode('utf-8')
    if compressed:
        headers['Accept-Encoding'] = 'gzip'
    request = urllib.request.Request(url, data=data, headers=headers)
    if pages is not None:
        key = pages.key(url, data, payload['page'])
        cached = pages.read(key)
        if cached is not None:
            return cached

    def decode(response):
        body = response.read()
        if compressed and getattr(response, 'headers', {}).get('Content-Encoding', '').casefold() == 'gzip':
            result = json.loads(gzip.decompress(body).decode('utf-8-sig'))
            if pages is not None:
                pages.store(key, body, result)
            return result
        return json.loads(body.decode('utf-8-sig'))
    return fetch(request, decode, timeout=timeout)
