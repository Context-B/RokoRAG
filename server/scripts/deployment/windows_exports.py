"""Drive Windows physical exports while the installation owns its WSLC session.

run_worker polls the existing backup job store through the Console container,
runs Percona tools inside PostgreSQL, and sends ciphertext to the paired Native
delivery endpoint. Plain database files remain on the installation's WSL volume.
"""
import base64
import hashlib
import hmac
import json
import logging
from pathlib import PurePosixPath
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
from uuid import UUID

from scripts.deployment.encryption_keys import EncryptionKeys
from scripts.deployment.tde import VERIFY_DATABASE_SQL
from rokorag.native.v1.encryption_key_pb2 import DATABASE_TDE_KEYRING
from shared.native_enrollment import Client

ROOT = PurePosixPath("/run/rokorag-backup-export")


class WindowsExports:
    """Execute jobs in one installation using its WSLC session and enrolled controller identity."""

    def __init__(self, config, state, release):
        self.release_digest = hashlib.sha256((release / "release-manifest.json").read_bytes()).hexdigest()
        self.state = state
        self.config = config
        self.stack = config["stack"]
        self.wsl = ["wslc", "--session", self.stack]
        self.pg = self.stack + "-postgres"
        self.console = self.stack + "-console"
        self.installation = str(UUID(json.loads((state / "runtime.json").read_text())["id"]))
        identity = json.loads((state / "identity/identity.json").read_text())
        self.config["native_pairing"] = {"identity": identity}
        self.native = Client(identity, state / "identity")

    def command(self, *args, value=None):
        """Run WSLC with literal arguments and optional private JSON stdin, returning stdout bytes."""
        return subprocess.run([*self.wsl, *map(str, args)], check=True, capture_output=True,
                              input=json.dumps(value).encode() if value is not None else None).stdout

    def control(self, action, job=None, **fields):
        """Send an internal job command to the Console container and decode its JSON response."""
        return json.loads(self.command("exec", "-i", self.console, "/usr/local/bin/rokorag-secret-entrypoint",
                          "python", "-m", "console.windows_export_worker",
                          value=dict(action=action, id=job and job["id"], **fields)))

    def key(self, job):
        """Obtain Native key bytes only if their digest matches the running PostgreSQL keyring."""
        from shared.audit_context import AuditContext
        attribution = json.loads(job["audit_context"])
        key = EncryptionKeys(self.config, self.installation, audit_context=AuditContext(**attribution)).resolve(DATABASE_TDE_KEYRING)
        mounted = self.command("exec", "-u", "postgres", self.pg, "sha256sum", "/run/rokorag-keys/tde.keyring").split()[0]
        if not hmac.compare_digest(mounted, hashlib.sha256(key).hexdigest().encode()):
            raise ValueError("Native recovery material differs from the PostgreSQL keyring.")
        return key

    def recovery_credentials(self, user, database):
        """Read allowlisted service secrets and the maintenance client needed by the recovered realm."""
        from scripts.deployment.docker_operations import SECRET_KEYS
        return dict(secrets={name: (self.state / "secrets" / name).read_text()
                                 for name in SECRET_KEYS if (self.state / "secrets" / name).is_file()},
                        maintenance=json.loads((self.state / "identity-maintenance/state.json").read_text()),
                        postgres_user=user, postgres_db=database)

    def copy_database(self, job, work, user):
        """Run Percona's copy and verification under a job-specific process group for cancellation."""
        script = ('echo $$ > "$1/copy.pid"; mkdir "$1/database"; cp -a "$PGDATA/pg_tde" "$1/database/"; '
                  'pg_tde_basebackup -U "$2" -D "$1/database" --format=plain --wal-method=stream --encrypt-wal --checkpoint=spread; '
                  'test -s "$1/database/pg_tde/wal_keys"; pg_verifybackup -s -n --ignore=pg_tde/wal_keys "$1/database"')
        command = [*self.wsl, "exec", "-u", "postgres", self.pg, "setsid", "--wait", "bash", "-ec",
                   script, "backup", str(work), user]
        with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            # Use the same one-day ceiling as the Linux physical backup engine.
            deadline = time.monotonic() + 24 * 3600
            while True:
                try:
                    if process.wait(timeout=5) != 0:
                        raise ValueError("PostgreSQL physical backup or verification failed.")
                    return
                except subprocess.TimeoutExpired:
                    if self.control("check", job) or time.monotonic() > deadline:
                        self.stop_copy(work)
                        raise InterruptedError

    def stop_copy(self, work):
        """Stop only the recorded process group whose argument still identifies this private job."""
        self.command("exec", "-u", "postgres", self.pg, "bash", "-ec",
                     'test -f "$1/copy.pid" || exit 0; read -r pid < "$1/copy.pid"; '
                     '[[ $pid =~ ^[1-9][0-9]*$ ]] || exit 1; '
                     'test -r "/proc/$pid/cmdline" || exit 0; '
                     'tr "\\0" "\\n" < "/proc/$pid/cmdline" | grep -Fxq -- "$1" || exit 0; '
                     'kill -TERM -- "-$pid" || true', "backup", work)

    def create(self, job, work):
        """Take and verify the physical backup, then seal it in a network-isolated WSL container."""
        policy = job["payload"]["policy"]
        user = self.config["settings"].get("POSTGRES_USER", "rokorag")
        database = self.config["settings"].get("POSTGRES_DB", "rokorag")
        postgres = json.loads(self.command("inspect", self.pg))[0]
        if not any(mount.get("Type") == "volume" and mount.get("Name") == self.stack + "-backup-staging"
                   and mount.get("Destination") == str(ROOT) for mount in postgres["Mounts"]):
            raise ValueError("PostgreSQL is missing its installation's private WSL staging volume.")
        sql = ["exec", "-u", "postgres", self.pg, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", database, "-c"]
        if self.command(*sql, VERIFY_DATABASE_SQL).splitlines()[:1] != [b"t"]:
            raise ValueError("PostgreSQL TDE verification failed. The backup was not started.")
        if self.command(*sql, "SELECT count(*) FROM pg_tablespace WHERE spcname NOT IN ('pg_default','pg_global')").strip() != b"0":
            raise ValueError("External PostgreSQL tablespaces cannot be exported.")
        data_size = int(self.command(*sql, "SELECT sum(pg_database_size(oid)) FROM pg_database"))
        available, total = map(int, self.command("exec", self.pg, "df", "-B1", "--output=avail,size", ROOT).splitlines()[-1].split())
        # Allow for the physical copy, tar, age plaintext input and ciphertext, as in the Linux engine.
        if available < 5 * data_size + max(policy["reserve_gib"] * 1024**3, total * policy["reserve_percent"] / 100):
            raise ValueError("Insufficient free space on the private WSL staging volume.")
        key = self.key(job)
        material = self.recovery_credentials(user, database)
        self.command("exec", self.pg, "install", "-d", "-m", "0700", "-o", "postgres", "-g", "postgres", work)
        self.control("progress", job, stage="copy", message="Creating and verifying the PostgreSQL physical backup.")
        # Preserve Percona's WAL encryption metadata before the streamed base backup.
        self.copy_database(job, work, user)
        if material != self.recovery_credentials(user, database):
            raise ValueError("Application credentials changed during the physical backup. Retry the export.")
        if not hmac.compare_digest(self.key(job), key):
            raise ValueError("The database encryption key changed during backup.")
        if self.control("check", job):
            raise InterruptedError
        self.control("progress", job, stage="package", message="Encrypting the database and matching TDE recovery material.")
        pg_image = postgres["Config"]["Image"]
        image = json.loads(self.command("inspect", self.console))[0]["Config"]["Image"]
        metadata = dict(backup_type="full", encryption="age", image=pg_image, installation_id=self.installation,
                        postgres_version=self.command(*sql, "SHOW server_version").decode().strip(),
                        created_at=datetime.now(timezone.utc).isoformat())
        metadata.update(console_image=image, release_sha256=self.release_digest)
        package = json.loads(self.command("run", "--rm", "-i", "--network", "none",
            "--label", f"rokorag.backup-job={job['id']}", "--label", f"rokorag.installation={self.stack}",
            "-v", f"{self.stack}-backup-staging:{ROOT}", "--entrypoint", "/app/.venv/bin/python",
            image, "-m", "console.windows_export_worker", "pack", value=dict(id=job["id"], metadata=metadata, material=material,
            policy=policy, key=base64.b64encode(key).decode(), key_sha256=hashlib.sha256(key).hexdigest())))
        stamp = datetime.fromisoformat(job["created_at"]).strftime("%Y%m%dT%H%M%SZ")
        package.update(name=f"backup-{self.installation}-{stamp}-{job['id']}.tar.age",
                       export_path=job["payload"]["windows_path"])
        self.control("pending", job, package=package)
        return package

    def deliver(self, job, work, package):
        """Reconcile a lost acknowledgement, or stream the same encrypted package to Native."""
        destination = job["payload"]
        endpoint = "/controller/v1/storage-sources/" + str(UUID(destination["source_id"])) + "/backup-package?"
        policy = destination["policy"]
        query = urlencode(dict(path=destination["relative_path"], directoryKey=destination["directory_key"],
                               name=package["name"], size=package["size"], sha256=package["sha256"],
                               retention=policy["retention"], keep=policy["keep"], reserveGiB=policy["reserve_gib"],
                               reservePercent=policy["reserve_percent"], rollover=str(policy["space_rollover"]).lower()))
        # Both requests may verify a multi-GiB file after the last network byte. The
        # pairing API's short metadata timeout would repeatedly interrupt that readback.
        verify_timeout = 24 * 3600
        check = self.native.connection()
        try:
            check.timeout = verify_timeout
            check.request("GET", endpoint + query)
            response = check.getresponse()
            if response.status != 200:
                raise OSError("Cannot verify the Windows destination.")
            if json.loads(response.read())["verified"]:
                return True
        finally:
            check.close()
        if self.control("check", job):
            return False
        connection = self.native.connection()
        connection.timeout = verify_timeout
        try:
            with subprocess.Popen([*self.wsl, "exec", self.pg, "cat", str(work / "package.tar.age")],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as reader:
                try:
                    connection.request("PUT", endpoint + query, body=reader.stdout,
                                       headers={"Content-Length": str(package["size"]), "Content-Type": "application/octet-stream"})
                    response = connection.getresponse()
                    if response.status != 200 or not json.loads(response.read())["verified"]:
                        raise OSError("Windows delivery could not be verified.")
                finally:
                    reader.stdout.close()
                    if reader.poll() is None:
                        reader.kill()
            return True
        finally:
            connection.close()

    def tick(self):
        """Process one durable job; preserve pending ciphertext on all delivery failures."""
        job = self.control("tick")
        if not job:
            return
        work = ROOT / UUID(job["id"]).hex
        package = job["pending"]
        if not package:
            try:
                if job["cancel"]:
                    raise InterruptedError
                if job["state"] != "queued":
                    raise ValueError("Physical backup was interrupted. Start a new backup.")
                package = self.create(job, work)
            except (InterruptedError, ValueError, OSError, subprocess.SubprocessError) as error:
                # A lost acknowledgement of the durable pending record must never discard its ciphertext.
                current = self.control("tick")
                if current and current["id"] == job["id"] and current["pending"]:
                    return
                self.cleanup(work)
                if isinstance(error, InterruptedError):
                    self.control("cancelled", job)
                else:
                    self.control("failed", job, message=str(error) if isinstance(error, ValueError)
                                 else "Physical backup failed. Check PostgreSQL, Native and staging capacity.")
                return
        try:
            delivered = self.deliver(job, work, package)
        except Exception:
            self.control("retry-later", job, message="Delivery pending. Check Windows permissions and free space. The encrypted package will retry in five minutes.")
            return
        self.cleanup(work)
        if delivered:
            self.control("complete", job, package=package)
        else:
            self.control("cancelled", job)

    def cleanup(self, work):
        """Remove only this installation's generated UUID child of the private staging mount."""
        if work.parent != ROOT or UUID(work.name).hex != work.name:
            raise ValueError("Invalid staging directory.")
        self.stop_copy(work)
        # A killed WSLC client can leave its packaging container running in the session.
        helpers = self.command("container", "list", "--all", "-q", "--filter", f"label=rokorag.backup-job={work.name}",
                               "--filter", f"label=rokorag.installation={self.stack}").decode().split()
        for helper in helpers:
            self.command("remove", "-f", helper)
        self.command("exec", self.pg, "rm", "-rf", "--", work)


def run_worker(config, state, release):
    """Poll for manual and due jobs until the owning Windows deployment process stops."""
    import msvcrt
    worker = WindowsExports(config, state, release)
    # Windows releases the byte-range lease on process exit, including after a host crash.
    with (state / "backup-worker.lock").open("a+b") as lease:
        lease.seek(0)
        msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
        stopped = threading.Event()
        def watch_owner():
            """An EOF on the private stdin pipe signals that the WSLC session owner exited."""
            sys.stdin.buffer.read(1)
            stopped.set()
        threading.Thread(target=watch_owner, daemon=True).start()
        while not stopped.is_set():
            try:
                worker.tick()
            except Exception as error:
                # Transport exceptions can contain secrets. Keep the failure category for diagnostics.
                logging.warning("Windows backup worker will retry (%s)", type(error).__name__)
                stopped.wait(30)
            # Keep idle WSLC exec traffic low while starting manual jobs promptly.
            stopped.wait(5)
