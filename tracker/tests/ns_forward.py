"""Forwards TCP connections to a Unix socket. Run inside the frozen-network test's namespace:

    python -I ns_forward.py <port> <unix socket path>

Stdlib only, since it runs with -I. The test process imports pipe() from here for the other side.
"""

import socket
import sys
import threading

CHUNK = 65536


def pipe(source: socket.socket, target: socket.socket) -> None:
    """Copies bytes one way until either side closes, then closes both."""
    try:
        while data := source.recv(CHUNK):
            target.sendall(data)
    except OSError:
        pass
    finally:
        for end in (source, target):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            end.close()


def join(one: socket.socket, other: socket.socket) -> None:
    threading.Thread(target=pipe, args=(one, other), daemon=True).start()
    threading.Thread(target=pipe, args=(other, one), daemon=True).start()


def main(port: int, path: str) -> None:
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", port))
    listener.listen(16)
    while True:
        client, _ = listener.accept()
        upstream = socket.socket(socket.AF_UNIX)
        try:
            upstream.connect(path)
        except OSError:
            upstream.close()
            client.close()
            continue
        join(client, upstream)


if __name__ == "__main__":
    main(int(sys.argv[1]), sys.argv[2])
