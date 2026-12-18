"""
Protocol benchmark for the Omni error tracker.

Sends the same fake error reports to a local receiver over several protocols
and compares speed, bytes on the wire and CPU cost.

Protocols tested (all encrypted with TLS unless the name says "plain"):
  h1          HTTPS, HTTP/1.1, connection reused (keep-alive)
  h1-noreuse  HTTPS, HTTP/1.1, new connection + TLS handshake per report
  h2          HTTPS, HTTP/2 (one connection, many requests at once)
  grpc        gRPC over TLS, Protocol Buffers instead of JSON
  tcp         Raw TCP + TLS, our own framing (4-byte length + JSON)
  h1-plain    HTTP/1.1 with NO TLS. Reference only, to show what TLS costs.
              Not an option for production (HIPAA encryption in transit).

Usage:
  python bench.py                         # defaults: 10,000 reports, concurrency 1 and 10
  python bench.py --n 2000 --concurrency 1
  python bench.py --protocols h1,h2,grpc

Run it with --host pointing at another machine/container to include a real
network hop (see README).
"""

import argparse
import asyncio
import json
import os
import random
import ssl
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEN = HERE / "_gen"
ALL_PROTOCOLS = ["h1", "h1-noreuse", "h2", "grpc", "tcp", "h1-plain"]

# --------------------------------------------------------------------------
# Fake error reports: only the allowlisted fields our catcher would send.
# No messages, no variables, no real URLs. Route patterns only.
# --------------------------------------------------------------------------
APPS = ["data-crunch", "smart-route", "forms", "patient-hub", "onboarding", "handoff", "einstein"]
ERRORS = ["KeyError", "ValueError", "TypeError", "AttributeError", "IntegrityError", "TimeoutError"]
ROUTES = ["/patients/<id>/", "/forms/<id>/submit/", "/api/v1/routes/<id>/", "/visits/<id>/notes/", "/healthz"]
FILES = ["apps/core/views.py", "apps/core/services.py", "apps/api/serializers.py",
         "django/core/handlers/base.py", "django/db/models/query.py", "apps/tasks/jobs.py"]
FUNCS = ["get", "post", "dispatch", "save", "validate", "run", "_fetch", "handle", "process"]


def make_report(rng: random.Random) -> dict:
    frames = [
        {"file": rng.choice(FILES), "function": rng.choice(FUNCS),
         "line": rng.randint(1, 900), "in_app": rng.random() < 0.6}
        for _ in range(rng.randint(8, 20))
    ]
    return {
        "app": rng.choice(APPS),
        "environment": "production",
        "error_type": rng.choice(ERRORS),
        "route": rng.choice(ROUTES),
        "timestamp_ms": int(time.time() * 1000),
        "frames": frames,
    }


def make_reports(n: int, seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    return [make_report(rng) for _ in range(n)]


# --------------------------------------------------------------------------
# Self-signed TLS certificate (local testing only)
# --------------------------------------------------------------------------
def ensure_cert() -> tuple[Path, Path]:
    GEN.mkdir(exist_ok=True)
    cert, key = GEN / "cert.pem", GEN / "key.pem"
    if cert.exists() and key.exists():
        return cert, key
    from datetime import datetime, timedelta, timezone
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
         .public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
         .add_extension(x509.SubjectAlternativeName([
             x509.DNSName("localhost"), x509.DNSName("receiver"),
             x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
         .sign(k, hashes.SHA256()))
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM,
                                    serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return cert, key


# --------------------------------------------------------------------------
# gRPC code generation (Protocol Buffers schema for the same report)
# --------------------------------------------------------------------------
PROTO = """
syntax = "proto3";
package omnierrors;
message Frame { string file = 1; string function = 2; int32 line = 3; bool in_app = 4; }
message ErrorReport {
  string app = 1; string environment = 2; string error_type = 3; string route = 4;
  int64 timestamp_ms = 5; repeated Frame frames = 6;
}
message Ack { bool ok = 1; }
service Receiver { rpc Send (ErrorReport) returns (Ack); }
"""


def ensure_grpc_code():
    GEN.mkdir(exist_ok=True)
    if not (GEN / "errors_pb2.py").exists():
        (GEN / "errors.proto").write_text(PROTO)
        from grpc_tools import protoc
        rc = protoc.main(["protoc", f"-I{GEN}", f"--python_out={GEN}",
                          f"--grpc_python_out={GEN}", str(GEN / "errors.proto")])
        if rc != 0:
            sys.exit("gRPC code generation failed")
    if str(GEN) not in sys.path:
        sys.path.insert(0, str(GEN))
    import errors_pb2, errors_pb2_grpc  # noqa: E401
    return errors_pb2, errors_pb2_grpc


def to_pb(pb2, r: dict):
    return pb2.ErrorReport(
        app=r["app"], environment=r["environment"], error_type=r["error_type"],
        route=r["route"], timestamp_ms=r["timestamp_ms"],
        frames=[pb2.Frame(**f) for f in r["frames"]])


# --------------------------------------------------------------------------
# Servers (each runs in its own process so we can measure its CPU)
# --------------------------------------------------------------------------
REQUIRED = ("app", "error_type", "frames")


async def asgi_app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    body = b""
    while True:
        msg = await receive()
        body += msg.get("body", b"")
        if not msg.get("more_body"):
            break
    status = 202
    try:
        data = json.loads(body)
        if not all(k in data for k in REQUIRED):
            status = 400
    except ValueError:
        status = 400
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-length", b"0")]})
    await send({"type": "http.response.body", "body": b""})


def serve(proto: str, host: str, port: int):
    cert, key = ensure_cert()
    if proto in ("h1", "h1-noreuse", "h2", "h1-plain"):
        from hypercorn.asyncio import serve as hserve
        from hypercorn.config import Config
        cfg = Config()
        cfg.bind = [f"{host}:{port}"]
        cfg.accesslog = None
        cfg.errorlog = None
        cfg.keep_alive_timeout = 60
        cfg.keep_alive_max_requests = 10_000_000  # default 1000 drops HTTP/2 connections mid-test
        if proto != "h1-plain":
            cfg.certfile, cfg.keyfile = str(cert), str(key)
            cfg.alpn_protocols = ["h2", "http/1.1"]
        asyncio.run(hserve(asgi_app, cfg))

    elif proto == "grpc":
        import grpc
        pb2, pb2_grpc = ensure_grpc_code()

        class Receiver(pb2_grpc.ReceiverServicer):
            async def Send(self, request, context):
                return pb2.Ack(ok=bool(request.app and request.error_type and request.frames))

        async def run():
            server = grpc.aio.server()
            pb2_grpc.add_ReceiverServicer_to_server(Receiver(), server)
            creds = grpc.ssl_server_credentials([(key.read_bytes(), cert.read_bytes())])
            server.add_secure_port(f"{host}:{port}", creds)
            await server.start()
            await server.wait_for_termination()
        asyncio.run(run())

    elif proto == "tcp":
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(cert, key)

        async def handle(reader, writer):
            try:
                while True:
                    hdr = await reader.readexactly(4)
                    (length,) = struct.unpack("!I", hdr)
                    body = await reader.readexactly(length)
                    try:
                        data = json.loads(body)
                        ok = all(k in data for k in REQUIRED)
                    except ValueError:
                        ok = False
                    writer.write(b"\x01" if ok else b"\x00")
                    await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionResetError):
                pass
            finally:
                writer.close()

        async def run():
            srv = await asyncio.start_server(handle, host, port, ssl=ctx)
            async with srv:
                await srv.serve_forever()
        asyncio.run(run())
    else:
        sys.exit(f"unknown protocol {proto}")


# --------------------------------------------------------------------------
# Clients. Each returns an async "send(report)" plus a close().
# --------------------------------------------------------------------------
async def make_sender(proto: str, host: str, port: int, cert: Path, concurrency: int):
    if proto in ("h1", "h1-noreuse", "h2", "h1-plain"):
        import httpx
        scheme = "http" if proto == "h1-plain" else "https"
        verify = False if proto == "h1-plain" else ssl.create_default_context(cafile=str(cert))
        limits = (httpx.Limits(max_keepalive_connections=0, max_connections=concurrency)
                  if proto == "h1-noreuse"
                  else httpx.Limits(max_keepalive_connections=concurrency, max_connections=concurrency))
        client = httpx.AsyncClient(http2=(proto == "h2"), http1=(proto != "h2"),
                                   verify=verify, limits=limits, timeout=10)
        url = f"{scheme}://{host}:{port}/api/errors/v1/events"
        headers = {"content-type": "application/json", "x-omni-app-key": "bench-key"}

        async def send(r):
            resp = await client.post(url, content=json.dumps(r).encode(), headers=headers)
            if resp.status_code != 202:
                raise RuntimeError(f"bad status {resp.status_code}")
        return send, client.aclose

    if proto == "grpc":
        import grpc
        pb2, pb2_grpc = ensure_grpc_code()
        creds = grpc.ssl_channel_credentials(root_certificates=cert.read_bytes())
        channel = grpc.aio.secure_channel(f"{host}:{port}", creds,
                                          options=[("grpc.ssl_target_name_override", "localhost")])
        stub = pb2_grpc.ReceiverStub(channel)
        meta = (("x-omni-app-key", "bench-key"),)

        async def send(r):
            ack = await stub.Send(to_pb(pb2, r), metadata=meta, timeout=10)
            if not ack.ok:
                raise RuntimeError("not ok")
        return send, channel.close

    if proto == "tcp":
        ctx = ssl.create_default_context(cafile=str(cert))
        ctx.check_hostname = False  # self-signed, local test
        pool: asyncio.Queue = asyncio.Queue()
        conns = []
        for _ in range(concurrency):
            reader, writer = await asyncio.open_connection(host, port, ssl=ctx)
            conns.append(writer)
            pool.put_nowait((reader, writer))

        async def send(r):
            reader, writer = await pool.get()
            try:
                body = json.dumps(r).encode()
                writer.write(struct.pack("!I", len(body)) + body)
                await writer.drain()
                if await reader.readexactly(1) != b"\x01":
                    raise RuntimeError("not ok")
            finally:
                pool.put_nowait((reader, writer))

        async def close():
            for w in conns:
                w.close()
        return send, close

    raise ValueError(proto)


# --------------------------------------------------------------------------
# Byte-counting proxy: sits between client and server and counts every byte
# on the wire in both directions (headers, TLS handshakes, framing, all of it).
# --------------------------------------------------------------------------
class CountingProxy:
    def __init__(self, target_host, target_port):
        self.th, self.tp = target_host, target_port
        self.up = self.down = 0
        self.server = None

    async def _pipe(self, reader, writer, direction):
        try:
            while data := await reader.read(65536):
                if direction == "up":
                    self.up += len(data)
                else:
                    self.down += len(data)
                writer.write(data)
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()

    async def _handle(self, cr, cw):
        sr, sw = await asyncio.open_connection(self.th, self.tp)
        await asyncio.gather(self._pipe(cr, sw, "up"), self._pipe(sr, cw, "down"))

    async def start(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()


# --------------------------------------------------------------------------
# Running one test
# --------------------------------------------------------------------------
async def run_load(send, reports, concurrency, latencies=None):
    queue: asyncio.Queue = asyncio.Queue()
    for r in reports:
        queue.put_nowait(r)
    errors = 0

    async def worker():
        nonlocal errors
        while True:
            try:
                r = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            t0 = time.perf_counter()
            try:
                await send(r)
            except Exception:
                errors += 1
                continue
            if latencies is not None:
                latencies.append((time.perf_counter() - t0) * 1000)

    await asyncio.gather(*(worker() for _ in range(concurrency)))
    return errors


def pct(values, p):
    values = sorted(values)
    if not values:
        return float("nan")
    k = (len(values) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(values) - 1)
    return values[f] + (values[c] - values[f]) * (k - f)


def wait_for_port(host, port, timeout=15):
    import socket
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"server on {host}:{port} did not start")


async def bench_one(proto, args, reports, concurrency, server_proc):
    import psutil
    cert, _ = ensure_cert()
    host, port = args.host, args.port

    # 1. Warm-up (not counted)
    send, close = await make_sender(proto, host, port, cert, concurrency)
    await run_load(send, reports[: args.warmup], concurrency)

    # 2. Timed run
    sp = psutil.Process(server_proc.pid) if server_proc else None
    s_cpu0 = sum(sp.cpu_times()[:2]) if sp else 0.0
    c_cpu0 = time.process_time()
    latencies: list[float] = []
    t0 = time.perf_counter()
    errors = await run_load(send, reports, concurrency, latencies)
    wall = time.perf_counter() - t0
    c_cpu = time.process_time() - c_cpu0
    s_cpu = (sum(sp.cpu_times()[:2]) - s_cpu0) if sp else float("nan")
    await close()

    # 3. Bytes on the wire, through the counting proxy (separate, smaller pass)
    bytes_per = float("nan")
    if not args.no_bytes:
        proxy = CountingProxy(host, port)
        pport = await proxy.start()
        bsend, bclose = await make_sender(proto, "127.0.0.1", pport, cert, concurrency)
        sample = reports[: args.byte_sample]
        await run_load(bsend, sample, concurrency)
        await bclose()
        await asyncio.sleep(0.2)
        await proxy.stop()
        bytes_per = (proxy.up + proxy.down) / len(sample)

    ok = len(latencies)
    return {
        "protocol": proto, "concurrency": concurrency, "sent": ok, "errors": errors,
        "reports_per_sec": ok / wall if wall else float("nan"),
        "p50_ms": pct(latencies, 50), "p95_ms": pct(latencies, 95), "p99_ms": pct(latencies, 99),
        "mean_ms": statistics.fmean(latencies) if latencies else float("nan"),
        "bytes_per_report": bytes_per,
        "client_cpu_us_per_report": c_cpu / ok * 1e6 if ok else float("nan"),
        "server_cpu_us_per_report": s_cpu / ok * 1e6 if ok else float("nan"),
    }


def start_server(proto, args):
    p = subprocess.Popen([sys.executable, str(HERE / "bench.py"), "serve",
                          "--proto", proto, "--host", args.bind, "--port", str(args.port)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        wait_for_port(args.host, args.port)
    except RuntimeError:
        p.kill()
        err = p.stderr.read().decode()[-2000:]
        raise RuntimeError(f"{proto} server failed to start:\n{err}")
    return p


def print_table(rows):
    cols = [("protocol", "Protocol", "{}"), ("concurrency", "Conc", "{}"),
            ("reports_per_sec", "Reports/s", "{:,.0f}"), ("p50_ms", "p50 ms", "{:.2f}"),
            ("p95_ms", "p95 ms", "{:.2f}"), ("p99_ms", "p99 ms", "{:.2f}"),
            ("bytes_per_report", "Bytes/report", "{:,.0f}"),
            ("client_cpu_us_per_report", "Client CPU us", "{:,.0f}"),
            ("server_cpu_us_per_report", "Server CPU us", "{:,.0f}"),
            ("errors", "Errors", "{}")]
    table = [[h for _, h, _ in cols]]
    for r in rows:
        table.append([f.format(r[k]) if r[k] == r[k] else "n/a" for k, _, f in cols])
    widths = [max(len(row[i]) for row in table) for i in range(len(cols))]
    for i, row in enumerate(table):
        print("  ".join(c.rjust(w) if j else c.ljust(w) for j, (c, w) in enumerate(zip(row, widths))))
        if i == 0:
            print("  ".join("-" * w for w in widths))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        ap = argparse.ArgumentParser()
        ap.add_argument("serve")
        ap.add_argument("--proto", required=True)
        ap.add_argument("--host", default="127.0.0.1")
        ap.add_argument("--port", type=int, default=8443)
        a = ap.parse_args()
        serve(a.proto, a.host, a.port)
        return

    ap = argparse.ArgumentParser(description="Omni error tracker protocol benchmark")
    ap.add_argument("--n", type=int, default=10_000, help="reports per test (default 10000)")
    ap.add_argument("--concurrency", default="1,10",
                    help="comma list of concurrent senders (default 1,10)")
    ap.add_argument("--protocols", default=",".join(ALL_PROTOCOLS))
    ap.add_argument("--warmup", type=int, default=300)
    ap.add_argument("--byte-sample", type=int, default=500)
    ap.add_argument("--no-bytes", action="store_true", help="skip the bytes-on-the-wire pass")
    ap.add_argument("--host", default="127.0.0.1", help="where the client connects")
    ap.add_argument("--bind", default="127.0.0.1", help="where the server listens")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--remote-server", action="store_true",
                    help="don't start servers here; one is already running at --host "
                         "(run one protocol at a time; server CPU shows n/a)")
    ap.add_argument("--out", default="results.json")
    args = ap.parse_args()

    protos = [p.strip() for p in args.protocols.split(",") if p.strip()]
    bad = [p for p in protos if p not in ALL_PROTOCOLS]
    if bad:
        sys.exit(f"unknown protocol(s): {bad}. Choose from {ALL_PROTOCOLS}")
    concs = [int(c) for c in args.concurrency.split(",")]

    ensure_cert()
    if "grpc" in protos:
        ensure_grpc_code()
    reports = make_reports(args.n)
    sizes = [len(json.dumps(r)) for r in reports[:1000]]
    print(f"Report JSON size: avg {statistics.fmean(sizes):.0f} bytes, "
          f"{args.n:,} reports per test, warm-up {args.warmup}\n")

    rows = []
    for proto in protos:
        proc = None if args.remote_server else start_server(proto, args)
        try:
            for c in concs:
                print(f"running {proto} at concurrency {c} ...", flush=True)
                rows.append(asyncio.run(bench_one(proto, args, reports, c, proc)))
        finally:
            if proc:
                proc.terminate()
                proc.wait(timeout=5)
            time.sleep(0.3)

    print()
    print_table(rows)
    Path(args.out).write_text(json.dumps(rows, indent=2))
    print(f"\nSaved raw results to {args.out}")
    print("h1-plain has no encryption and is for reference only (not HIPAA-compliant).")


if __name__ == "__main__":
    main()
