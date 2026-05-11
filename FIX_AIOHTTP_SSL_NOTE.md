# FIX: aiohttp SSL cert error on Windows

If 'python bot_server.py' fails with 'ssl.SSLError: [ASN1] nested asn1 error':

    python -m pip install "aiohttp<3.10" --upgrade

Root cause: newer aiohttp loads Windows cert store at import time and chokes on corrupt certs.
