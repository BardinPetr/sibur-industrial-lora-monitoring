"""First start and offline certificate issuance. Runs in the pult image."""
import ipaddress
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

CA = Path("/authority")
TLS = Path("/broker")
CONFIG = Path("/generated")


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL)


def certificate(folder, name, cn, extensions):
    key = folder / f"{name}.key"
    req = folder / f"{name}.csr"
    ext = folder / f"{name}.ext"
    ext.write_text(extensions + "\n")
    openssl("genrsa", "-out", key, "2048")
    openssl("req", "-new", "-key", key, "-subj", "/CN=" + cn, "-out", req)
    openssl("x509", "-req", "-in", req, "-CA", CA / "ca.crt", "-CAkey", CA / "ca.key",
            "-set_serial", "0x" + secrets.token_hex(16), "-days", "825", "-sha256",
            "-extfile", ext, "-out", folder / f"{name}.crt")
    shutil.copyfile(CA / "ca.crt", folder / "ca.crt")


def prepare():
    # Bind mounts start out owned by root. The worker runs as 10001 without capabilities.
    os.chown("/worker", 10001, 10001)
    os.chmod("/worker", 0o700)
    # Keep CA private material outside the Mosquitto and ChirpStack mounts.
    secret = CA / "chirpstack.secret"
    if not secret.exists():
        secret.write_text(secrets.token_hex(32))
    source = Path("/templates")
    template = (source / "chirpstack.toml").read_text()
    (CONFIG / "chirpstack.toml").write_text(template.replace("__SIGNING_SECRET__", secret.read_text().strip()))
    shutil.copyfile(source / "region_ru864.toml", CONFIG / "region_ru864.toml")
    for path in CONFIG.glob("*.toml"):
        path.chmod(0o400)
        os.chown(path, 65534, -1)

    if not (CA / "ca.key").exists():
        if (CA / "ca.crt").exists() or (TLS / "broker.crt").exists():
            raise SystemExit("Нет ключа центра сертификации. Восстановите data/authority из резервной копии.")
        openssl("genrsa", "-out", CA / "ca.key", "3072")
    if not (CA / "ca.crt").exists():
        openssl("req", "-new", "-x509", "-key", CA / "ca.key", "-days", "3650",
                "-subj", "/CN=LoRaWAN gateway CA", "-out", CA / "ca.crt")

    host = os.environ["MQTT_SERVER_NAME"]
    try:
        san = "IP:" + str(ipaddress.ip_address(host))
    except ValueError:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host):
            raise SystemExit("MQTT_SERVER_NAME must be a DNS name or IP without port")
        san = "DNS:" + host
    marker = CA / "broker-name"
    files = ("ca.crt", "broker.crt", "broker.key")
    if (marker.exists() and marker.read_text() == host
            and all((TLS / name).is_file() for name in files)
            and subprocess.call(["openssl", "x509", "-checkend", "2592000", "-noout",
                                 "-in", TLS / "broker.crt"], stdout=subprocess.DEVNULL) == 0):
        return
    with tempfile.TemporaryDirectory() as work:
        certificate(Path(work), "broker", "mosquitto",
                    "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:mosquitto,DNS:localhost,"
                    "DNS:host.docker.internal,IP:127.0.0.1," + san)
        for name in files:
            dest = TLS / name
            shutil.copyfile(Path(work) / name, dest)
            dest.chmod(0o400)
            os.chown(dest, 1883, -1)
    marker.write_text(host)


def issue_files(gateway_id):
    if not re.fullmatch(r"[0-9a-f]{16}", gateway_id):
        raise ValueError("Gateway ID must contain 16 lowercase hex characters")
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        certificate(folder, "gw", gateway_id, "extendedKeyUsage=clientAuth")
        return {name: (folder / name).read_text() for name in ("ca.crt", "gw.crt", "gw.key")}


def issue(gateway_id):
    import io
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as archive:
        for name, value in issue_files(gateway_id).items():
            member = tarfile.TarInfo(name)
            member.mode = 0o600
            member.size = len(value.encode())
            archive.addfile(member, io.BytesIO(value.encode()))


def issuer():
    """Local only. Accept an EUI, never caller-provided OpenSSL options or paths."""
    import json
    import socketserver

    class Handler(socketserver.StreamRequestHandler):
        timeout = 5

        def handle(self):
            line = self.rfile.readline(18)
            if re.fullmatch(rb"[0-9a-f]{16}\n", line):
                result = issue_files(line[:-1].decode("ascii"))
                self.wfile.write(json.dumps(result).encode())

    path = Path("/run/issuer/gateway.sock")
    path.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(path), Handler) as server:
        server.serve_forever()


def token():
    import grpc
    from chirpstack_api import api
    path = Path("/credentials/api_token.txt")
    if os.getenv("CHIRPSTACK_TOKEN", "").strip() or (path.is_file() and path.read_text().strip()):
        return
    with grpc.insecure_channel(os.environ["CHIRPSTACK_API"]) as channel:
        client = api.InternalServiceStub(channel)
        for attempt in range(60):
            try:
                auth = client.Login(api.LoginRequest(email=os.environ["CHIRPSTACK_ADMIN_USER"],
                                    password=os.environ["CHIRPSTACK_ADMIN_PASSWORD"]), timeout=3)
                break
            except grpc.RpcError as error:
                code = error.code()
                if code in (grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED):
                    raise SystemExit("ChirpStack отклонил вход. Проверьте CHIRPSTACK_ADMIN_USER и "
                                     "CHIRPSTACK_ADMIN_PASSWORD или задайте CHIRPSTACK_TOKEN в .env.")
                if code not in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED,
                                grpc.StatusCode.INTERNAL, grpc.StatusCode.UNKNOWN):
                    raise SystemExit(f"Сбой входа ChirpStack ({code.name}). Проверьте docker compose logs chirpstack.")
                time.sleep(1)
        else:
            raise SystemExit(f"API ChirpStack не готов ({code.name}). Проверьте docker compose logs chirpstack postgres.")
        print("ChirpStack доступен. Выпускаю ключ пульта.")
        key = client.CreateApiKey(
            api.CreateApiKeyRequest(api_key=api.ApiKey(name="sibur-pult", is_admin=True)),
            metadata=(("authorization", "Bearer " + auth.jwt),), timeout=10)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(key.token + "\n")
        tmp.chmod(0o600)
        tmp.replace(path)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "prepare":
        prepare()
    elif sys.argv[1] == "issue":
        issue(sys.argv[2])
    elif sys.argv[1] == "issuer":
        issuer()
    elif sys.argv[1] == "token":
        token()
    elif sys.argv[1] == "health":
        import json
        from urllib.request import urlopen
        with urlopen("http://127.0.0.1:8080/api/health", timeout=4) as response:
            state = json.load(response)
        if not (state["db"] and state["chirpstack"] and state["mqtt"] == "подключён"):
            raise SystemExit("Waiting for PostgreSQL, ChirpStack and MQTT")
    else:
        raise SystemExit("Expected prepare, issue, issuer, health or token")
