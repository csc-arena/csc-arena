from http import HTTPStatus

from .server import Arena, route_request

arena = Arena()


def app(environ, start_response):
    headers = {
        "Content-Type": environ.get("CONTENT_TYPE", ""),
        "Content-Length": environ.get("CONTENT_LENGTH", ""),
        "Authorization": environ.get("HTTP_AUTHORIZATION", ""),
        "X-Forwarded-For": environ.get("HTTP_X_FORWARDED_FOR", ""),
        "Transfer-Encoding": environ.get("HTTP_TRANSFER_ENCODING", ""),
    }
    target = environ.get("RAW_URI")
    if target is None:
        target = environ["PATH_INFO"] + "?" + environ.get("QUERY_STRING", "")
    sock = environ.get("gunicorn.socket")
    if sock is not None:
        sock.settimeout(arena.timeout)
    status, headers, body = route_request(arena, environ["REQUEST_METHOD"], target, headers,
                                          environ["wsgi.input"], environ.get("REMOTE_ADDR", ""), sock)
    start_response(f"{status} {HTTPStatus(status).phrase}", headers)
    return [b"" if environ["REQUEST_METHOD"] == "HEAD" else body]
