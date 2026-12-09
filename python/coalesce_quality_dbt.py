"""Upload dbt Core artifacts to Coalesce Quality.

This module has no dependencies outside the Python standard library and runs
on Python 3.8 and later. You can install it with pip, or copy this one file
into your project or notebook.

From Python, for example in a notebook after a dbt command:

    from coalesce_quality_dbt import upload_dbt_artifacts

    upload_dbt_artifacts(token=my_token, project_dir="/path/to/dbt/project")

From the command line, to upload the artifacts that are already there:

    QUALITY_TOKEN=st-... python -m coalesce_quality_dbt upload

or to run dbt and upload its artifacts after it ends, with the exit code of dbt:

    QUALITY_TOKEN=st-... python -m coalesce_quality_dbt build --select my_model

The upload never raises and never changes the result of your dbt run, unless
you ask for it with raise_on_error=True.
"""

import base64
import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

__version__ = "0.1.0"

DEFAULT_ENDPOINT = "https://developer.synq.io"
"""The EU region. Use https://api.us.synq.io for the US region and
https://api.au.synq.io for the Australian region."""

INGEST_PATH = "/api/ingest/dbt/v1/invocation"

ARTIFACT_FILES = ("manifest.json", "run_results.json", "sources.json", "catalog.json")

# The request field of each artifact type, in the order the files are sent.
_ARTIFACT_FIELDS = {
    "manifest": "manifestJson",
    "run-results": "runResultsJson",
    "catalog": "catalogJson",
    "sources": "sourcesJson",
}

# Environment variables that tie an upload to the Airflow task that ran dbt.
COLLECTED_ENV_VARS = (
    "AIRFLOW_CTX_DAG_OWNER",
    "AIRFLOW_CTX_DAG_ID",
    "AIRFLOW_CTX_TASK_ID",
    "AIRFLOW_CTX_EXECUTION_DATE",
    "AIRFLOW_CTX_TRY_NUMBER",
    "AIRFLOW_CTX_DAG_RUN_ID",
)

_RETRY_DELAYS = (5, 10, 15)


class UploadError(Exception):
    """The upload failed. Raised only with raise_on_error=True."""


def _log(message):
    print("coalesce-quality-dbt: " + message, file=sys.stderr, flush=True)


def resolve_target_dir(project_dir=None, args=None):
    """Return the dbt target directory, as dbt resolves it.

    The order is: the QUALITY_TARGET_DIR environment variable, --target-path in
    the dbt arguments, the DBT_TARGET_PATH environment variable, target-path in
    dbt_project.yml, and then "target". A relative path is relative to
    project_dir.
    """
    project_dir = project_dir or os.getcwd()
    target = (
        os.environ.get("QUALITY_TARGET_DIR")
        or _target_path_from_args(args or [])
        or os.environ.get("DBT_TARGET_PATH")
        or _target_path_from_project(os.path.join(project_dir, "dbt_project.yml"))
        or "target"
    )
    return os.path.join(project_dir, target)


def _target_path_from_args(args):
    for i, arg in enumerate(args):
        if arg == "--target-path" and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith("--target-path="):
            return arg[len("--target-path=") :]
    return ""


def _target_path_from_project(path):
    # A top-level "target-path:" key. A full YAML parser is not in the standard library.
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"""^target-path\s*:\s*(?:"([^"]*)"|'([^']*)'|([^#\s]+))""", line)
                if m:
                    return next(g for g in m.groups() if g is not None)
    except OSError:
        pass
    return ""


_KIND_BY_NAME = {
    "manifest.json": "manifest",
    "run_results.json": "run-results",
    "catalog.json": "catalog",
    "sources.json": "sources",
}


def _is_json(content):
    try:
        json.loads(content)
        return True
    except ValueError:
        return False


def _artifact_type(content):
    """Return the artifact type from dbt_schema_version in its metadata."""
    try:
        version = json.loads(content)["metadata"]["dbt_schema_version"]
    except (ValueError, KeyError, TypeError):
        return None
    m = re.search(r"/dbt/([a-z-]+)/v\d+\.json$", str(version))
    if m and m.group(1) in _ARTIFACT_FIELDS:
        return m.group(1)
    return None


def _read_artifact(path):
    """Return (type, content), or None if the file is missing or not an artifact."""
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError:
        return None
    if not content:
        _log("%s is empty, skipping" % path)
        return None
    kind = _artifact_type(content)
    if kind is None:
        # Artifacts of old dbt versions have no dbt_schema_version: use the file name.
        kind = _KIND_BY_NAME.get(os.path.basename(path)) if _is_json(content) else None
    if kind is None:
        _log("%s is not a dbt artifact or is not valid JSON, skipping" % path)
        return None
    _log("%s found" % path)
    return kind, content


def collect_artifacts(target_dir, extra_artifacts=None):
    """Read the artifacts in target_dir, then the files in extra_artifacts.

    Each file is identified by the dbt_schema_version in its metadata, so a copy
    with another name works, for example run_results.json of an earlier command.
    """
    found = []
    seen = set()
    paths = [os.path.join(target_dir, name) for name in ARTIFACT_FILES]
    paths += list(extra_artifacts or [])
    for path in paths:
        artifact = _read_artifact(path)
        # The same file can be in target_dir and in extra_artifacts: send it once.
        if artifact and artifact[1] not in seen:
            seen.add(artifact[1])
            found.append(artifact)
    return found


def collect_env_vars(extra=None):
    """Return the Airflow context variables that are set, and the extra ones."""
    env = {name: os.environ[name] for name in COLLECTED_ENV_VARS if os.environ.get(name)}
    env.update({str(k): str(v) for k, v in (extra or {}).items()})
    return env


def collect_git_context(directory):
    """Return the clone URL, branch and commit of the repository in directory."""
    if shutil.which("git") is None:
        return {}

    def git(*args):
        try:
            out = subprocess.run(
                ["git"] + list(args),
                cwd=directory,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=True,
            ).stdout
            return out.decode("utf-8", "replace").strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    context = {
        "cloneUrl": git("remote", "get-url", "origin"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "commitSha": git("rev-parse", "HEAD"),
    }
    return {k: v for k, v in context.items() if v}


def _as_bytes(value):
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    return str(value).encode("utf-8")


def _b64(value):
    return base64.b64encode(value).decode("ascii")


def build_request(
    artifacts,
    args=None,
    exit_code=0,
    stdout=None,
    stderr=None,
    environment_vars=None,
    git_context=None,
):
    """Return the IngestInvocation request as a JSON-ready dict."""
    request = {
        "artifacts": [{_ARTIFACT_FIELDS[kind]: _b64(content)} for kind, content in artifacts],
        "uploaderVersion": "coalesce-quality-dbt-python/" + __version__,
    }
    if args:
        request["args"] = list(args)
    if exit_code:
        request["exitCode"] = int(exit_code)
    if stdout:
        request["stdOut"] = _b64(_as_bytes(stdout))
    if stderr:
        request["stdErr"] = _b64(_as_bytes(stderr))
    if environment_vars:
        request["environmentVars"] = dict(environment_vars)
    if git_context:
        request["gitContext"] = dict(git_context)
    return request


def _post(endpoint, token, body, timeout):
    req = urllib.request.Request(
        endpoint.rstrip("/") + INGEST_PATH,
        data=gzip.compress(body),
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
            "User-Agent": "coalesce-quality-dbt-python/" + __version__,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read()


def upload_dbt_artifacts(
    token=None,
    project_dir=None,
    target_dir=None,
    endpoint=None,
    args=None,
    exit_code=0,
    stdout=None,
    stderr=None,
    log_file=None,
    environment_vars=None,
    git_context=None,
    extra_artifacts=None,
    timeout=30,
    retries=3,
    raise_on_error=False,
):
    """Upload the dbt artifacts of one dbt run to Coalesce Quality.

    All arguments are optional:

    token: the token of the dbt Core integration. Default: the QUALITY_TOKEN
        environment variable. Keep it in a secret store, for example Azure Key
        Vault, and read it at run time.
    project_dir: the dbt project directory. Default: the current directory.
    target_dir: the directory with the artifacts. Default: see resolve_target_dir.
    endpoint: the API endpoint of your region. Default: the QUALITY_API_ENDPOINT
        environment variable, else https://developer.synq.io (EU). US:
        https://api.us.synq.io, Australia: https://api.au.synq.io.
    args: the dbt arguments of the run, for example ["build", "--select", "a"].
        Default: Coalesce Quality reads the command from run_results.json.
    exit_code: the exit code of dbt. Default: 0.
    stdout, stderr: the output of dbt, as str or bytes.
    log_file: a file with the output of dbt, sent as stdout.
    environment_vars: extra metadata, added to the Airflow context variables
        that are set.
    git_context: a dict with cloneUrl, branch and commitSha. Default: read with
        git from project_dir, if git is installed. False: do not send it.
    extra_artifacts: paths of more artifact files, for example the
        run_results.json of each earlier dbt command, copied before the next
        command wrote over it.
    timeout: the timeout of one attempt, in seconds.
    retries: how many times to try again after a failed attempt.
    raise_on_error: raise UploadError if the upload fails. Default: log the
        error and return False.

    Returns True if the upload was accepted.
    """
    try:
        token = token or os.environ.get("QUALITY_TOKEN", "")
        if not token:
            raise UploadError("no token: pass token= or set QUALITY_TOKEN")
        endpoint = endpoint or os.environ.get("QUALITY_API_ENDPOINT") or DEFAULT_ENDPOINT
        project_dir = project_dir or os.getcwd()
        if isinstance(args, str):
            args = shlex.split(args)
        target_dir = target_dir or resolve_target_dir(project_dir, args)

        artifacts = collect_artifacts(target_dir, extra_artifacts)
        if not artifacts:
            raise UploadError("no dbt artifacts found in %s" % target_dir)

        if log_file:
            with open(log_file, "rb") as f:
                stdout = f.read()
        if git_context is None:
            git_context = collect_git_context(project_dir)

        body = json.dumps(
            build_request(
                artifacts,
                args=args,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                environment_vars=collect_env_vars(environment_vars),
                git_context=git_context or None,
            )
        ).encode("utf-8")
    except UploadError as e:
        return _fail(str(e), raise_on_error)
    except Exception as e:  # noqa: BLE001 - an upload must never break the dbt run
        return _fail("could not build the upload: %r" % e, raise_on_error)

    _log("uploading %d artifacts from %s to %s" % (len(artifacts), target_dir, endpoint))
    error = None
    for attempt in range(retries + 1):
        try:
            _post(endpoint, token, body, timeout)
            _log("upload finished")
            return True
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            error = "HTTP %d: %s" % (e.code, detail)
            if e.code in (400, 401, 403, 404):
                break  # Trying again gives the same answer.
        except Exception as e:  # noqa: BLE001
            error = repr(e)
        _log("upload failed on attempt %d/%d: %s" % (attempt + 1, retries + 1, error))
        if attempt < retries:
            time.sleep(_RETRY_DELAYS[min(attempt, len(_RETRY_DELAYS) - 1)])
    return _fail("upload failed: %s" % error, raise_on_error)


def _fail(message, raise_on_error):
    if raise_on_error:
        raise UploadError(message)
    _log(message)
    return False


def main(argv=None):
    """`upload` uploads the artifacts. Any other arguments run dbt, then upload."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["upload"]:
        log_file = None
        if "--dbt-log-file" in argv:
            i = argv.index("--dbt-log-file")
            log_file = argv[i + 1] if i + 1 < len(argv) else None
        upload_dbt_artifacts(log_file=log_file)
        return 0

    dbt = os.environ.get("QUALITY_DBT_BIN", "dbt").strip() or "dbt"
    try:
        exit_code, out, err = run_dbt([dbt] + argv)
    except OSError as e:
        _log("could not run %s: %s" % (dbt, e))
        return 127
    upload_dbt_artifacts(args=argv, exit_code=exit_code, stdout=out, stderr=err)
    return exit_code


def run_dbt(command):
    """Run command, show its output as it comes, and return (exit code, stdout, stderr)."""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    captured = {}

    def pump(name, src, dst):
        chunks = []
        while True:
            chunk = os.read(src.fileno(), 65536)
            if not chunk:
                break
            chunks.append(chunk)
            dst.buffer.write(chunk)
            dst.flush()
        captured[name] = b"".join(chunks)

    threads = [
        threading.Thread(target=pump, args=("out", proc.stdout, sys.stdout)),
        threading.Thread(target=pump, args=("err", proc.stderr, sys.stderr)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    proc.stdout.close()
    proc.stderr.close()
    return proc.wait(), captured["out"], captured["err"]


if __name__ == "__main__":
    sys.exit(main())
