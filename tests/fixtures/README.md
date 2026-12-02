# Test-only TLS certificate

`localhost.crt` / `localhost.key` are a self-signed certificate pair used only by
`tests/test_transport.py` to test HTTPS, HTTP CONNECT and SOCKS5 against a local
loopback server. They are not trusted by the application and are never copied
into the Docker image.

Regenerate with:

```bash
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout localhost.key -out localhost.crt -days 3650 \
  -subj "/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
```
