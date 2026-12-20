"""Download pinned official releases at image build time only."""
from hashlib import sha256
from pathlib import Path

VERSION = "4.1.2"
BASE = "https://artifacts.chirpstack.io/downloads/chirpstack-gateway-bridge"
BINARY = "chirpstack-gateway-bridge"
ARCHIVES = {
    "amd64": "113c7e5bd42d06c66272506827d323ef6469980007500e8f161754ea4e6d2596",
    "arm64": "cc844c7a320e32d09eb92748e8cd5b352f978ecf56b90c58b6f19b8100bd7094",
    "armv7": "5fec7da945565b532e0b952f65d41288ff26dc9c13f9124b3346fe3b10d19652",
    "armv6": "78e3521b7f30a7a9eccb476cff1dc1ce0754011cde4cb5518b602683b5e8c39f",
}
# Checked independently in the emulator before executing a downloaded file.
BINARIES = {
    "amd64": "2e4c921a7e021282cbb4436d8849f4e0b3f2dd8cb8a4f57e3d82eae459e1913a",
    "arm64": "006430dbfcd001d3e957cd10df00106eaddaf0c5e872980bd56aa763e02150b7",
    "armv7": "2e0e543b233831908cd2387be1d654345b8cfc0159da20422c1f3523097ff68d",
    "armv6": "ef4319e2fd9aa3e4cd5951239c09f176a966747944021b252db6572f94ec1b82",
}


def install(dest):
    import io
    import tarfile
    import time
    from urllib.request import urlopen

    dest.mkdir(parents=True, exist_ok=True)
    for arch, digest in ARCHIVES.items():
        url = f"{BASE}/{BINARY}_{VERSION}_linux_{arch}.tar.gz"
        print(url, flush=True)
        for attempt in range(3):
            try:
                with urlopen(url, timeout=60) as result:
                    payload = result.read(32 << 20)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2)
        if sha256(payload).hexdigest() != digest:
            raise ValueError(f"{url}: unexpected archive checksum")
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            binary = archive.extractfile(BINARY).read()
            if sha256(binary).hexdigest() != BINARIES[arch]:
                raise ValueError(f"{url}: unexpected binary checksum")
            (dest / arch).write_bytes(binary)
            (dest / "LICENSE").write_bytes(archive.extractfile("LICENSE").read())


if __name__ == "__main__":
    import sys
    install(Path(sys.argv[1]))
