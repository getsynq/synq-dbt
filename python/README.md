# coalesce-quality-dbt (Python)

A Python uploader for dbt Core artifacts. It sends the same data as the `synq-dbt` binary, with one
HTTPS POST to the REST API of Coalesce Quality.

- It uses only the Python standard library. You install nothing else.
- It runs on Python 3.8 and later, so it works on the default runtime of Microsoft Fabric,
  Databricks, Airflow workers and most CI images.
- It is one file, `coalesce_quality_dbt.py`. You can install it with pip, or copy the file.
- By default, a failed upload never raises and never changes the result of your dbt run. You can
  choose to raise, warn or call your own function (see [Errors](#errors)).

## Install

With pip:

```shell
pip install "coalesce-quality-dbt @ git+https://github.com/getsynq/synq-dbt.git@main#subdirectory=python"
```

Without pip, copy [`coalesce_quality_dbt.py`](coalesce_quality_dbt.py) next to your code, or paste its
content into a notebook cell.

## The token

Create a dbt Core integration in Coalesce Quality (Settings -> Integrations -> dbt Core). The
integration gives you its token, which starts with `st-`.

The token has the minimal scope. It can only upload dbt artifacts to this one integration. It cannot
read data, or call any other API. Keep it in a secret store all the same, for example Azure Key Vault,
and read it when the upload runs. Do not write it in a notebook or in a file.

## Use it from Python

Call `upload_dbt_artifacts` after each dbt command:

```python
from coalesce_quality_dbt import upload_dbt_artifacts

upload_dbt_artifacts(token=token, project_dir="/path/to/dbt/project")
```

All arguments are optional:

| Argument | Default | What it does |
| --- | --- | --- |
| `token` | `QUALITY_TOKEN` environment variable | The token of the dbt Core integration. |
| `project_dir` | the current directory | The dbt project directory. |
| `target_dir` | as dbt finds it (see below) | The directory with the artifacts. |
| `endpoint` | `QUALITY_API_ENDPOINT`, else `https://developer.synq.io` | The API of your region. US: `https://api.us.synq.io`. Australia: `https://api.au.synq.io`. |
| `args` | read from `run_results.json` | The dbt arguments of the run, a list or a string, for example `"build --select orders"`. |
| `exit_code` | `0` | The exit code of dbt. |
| `stdout`, `stderr` | none | The output of dbt, as `str` or `bytes`. |
| `log_file` | none | A file with the output of dbt, sent as `stdout`. |
| `environment_vars` | none | More metadata, as a dict. The uploader adds the `AIRFLOW_CTX_*` variables that are set. |
| `git_context` | read with `git` in `project_dir` | A dict with `cloneUrl`, `branch` and `commitSha`. `False` sends no git context. |
| `extra_artifacts` | none | More artifact files to send, for example `run_results.json` of earlier commands (see below). |
| `timeout` | `30` | The timeout of one attempt, in seconds. |
| `retries` | `3` | How many times to try again after a failed attempt. A refused token is not tried again. |
| `on_error` | `"log"` | What to do if the upload fails (see below). |

The function returns `True` when Coalesce Quality accepted the upload.

### Errors

By default a failed upload does not stop your notebook or your job. The function logs the error and
returns `False`. Choose another behaviour with `on_error`:

| `on_error` | What happens if the upload fails |
| --- | --- |
| `"log"` (default) | The error goes to the `coalesce_quality_dbt` logger. The function returns `False`. |
| `"warn"` | The function gives an `UploadWarning` with `warnings.warn` and returns `False`. |
| `"raise"` | The function raises `UploadError`. |
| `"ignore"` | The function only returns `False`. |
| a function | The function calls it with the `UploadError`, then returns `False`. |

`UploadError` has `status`, the HTTP status of the last answer (`None` if there was no answer), and
`attempts`, how many times the upload was sent.

```python
from coalesce_quality_dbt import UploadError, upload_dbt_artifacts

# Stop the run if the upload fails.
upload_dbt_artifacts(token=token, on_error="raise")

# Report the error your own way, and keep going.
def report(error: UploadError):
    send_to_my_alerts("dbt upload failed (HTTP %s): %s" % (error.status, error))

upload_dbt_artifacts(token=token, on_error=report)
```

The uploader writes its progress and errors to the `coalesce_quality_dbt` logger, which prints to
stderr. To make it quiet, set the level of the logger:

```python
import logging

logging.getLogger("coalesce_quality_dbt").setLevel(logging.ERROR)
```

To send the messages to your own logging handlers in place of stderr, remove its handler and set
`propagate` to `True`.

The uploader sends `manifest.json`, `run_results.json`, `sources.json` and `catalog.json` from the
target directory, if they are there. It finds the target directory as dbt does, in this order:

1. The `QUALITY_TARGET_DIR` environment variable.
2. `--target-path` in `args`.
3. The `DBT_TARGET_PATH` environment variable.
4. `target-path` in `dbt_project.yml`.
5. `target`.

### More than one dbt command

Each dbt command writes `run_results.json` again. If you run more than one command before the
upload, copy `run_results.json` after each command, and give the copies in `extra_artifacts`. The
uploader finds the type of each file from its content, so the file name is free. Coalesce Quality
processes each command as its own invocation.

```python
import shutil

saved = []
for command in (["seed"], ["run"], ["test"]):
    run_dbt(command)  # your way to run dbt
    saved.append(shutil.copy("target/run_results.json", "/tmp/run_results_%s.json" % command[0]))

upload_dbt_artifacts(token=token, extra_artifacts=saved)
```

You can also upload after each command.

### Microsoft Fabric notebook

Keep the token in Azure Key Vault, and give the identity that runs the notebook read access to the
secret. Then, in the notebook, after dbt:

```python
token = notebookutils.credentials.getSecret("https://<your-vault>.vault.azure.net/", "<secret-name>")

from coalesce_quality_dbt import upload_dbt_artifacts

upload_dbt_artifacts(token=token, project_dir="/lakehouse/default/Files/<dbt project>")
```

If you run dbt with `dbtRunner` in the same notebook, give it the arguments and the result:

```python
from dbt.cli.main import dbtRunner

args = ["build", "--project-dir", project_dir]
result = dbtRunner().invoke(args)
upload_dbt_artifacts(token=token, project_dir=project_dir, args=args, exit_code=0 if result.success else 1)
```

## Use it from the command line

Upload the artifacts that are already there, like `synq-dbt synq_upload_artifacts`:

```shell
export QUALITY_TOKEN=st-...
coalesce-quality-dbt upload
coalesce-quality-dbt upload --dbt-log-file dbt.log
```

Or run dbt and upload when it ends, like `synq-dbt`. The command shows the output of dbt as it comes
and exits with the exit code of dbt:

```shell
coalesce-quality-dbt build --select orders
```

Without pip, use `python coalesce_quality_dbt.py` in place of `coalesce-quality-dbt`.

If the command gets SIGINT (Ctrl-C), SIGTERM or SIGQUIT while dbt runs, it sends SIGINT to dbt, so
dbt can cancel its queries. If dbt still runs after the grace period, the command stops it with
SIGKILL. Then it uploads the artifacts as usual, with the exit code of dbt.

A failed upload does not change the exit code. With `--fail-on-error` (for `upload`) or
`QUALITY_FAIL_ON_ERROR=true`, a failed upload exits with 1. If dbt failed, the command keeps the
exit code of dbt.

| Environment variable | Default | What it does |
| --- | --- | --- |
| `QUALITY_TOKEN` | none | The token of the dbt Core integration. |
| `QUALITY_API_ENDPOINT` | `https://developer.synq.io` | The API of your region. |
| `QUALITY_TARGET_DIR` | as dbt finds it | The directory with the artifacts. |
| `QUALITY_DBT_BIN` | `dbt` | The dbt command to run. |
| `QUALITY_FAIL_ON_ERROR` | `false` | If `true`, a failed upload exits with 1. |
| `QUALITY_DBT_CANCEL_GRACE_PERIOD` | `15s` | How long dbt has to stop after SIGINT, before SIGKILL. For example `30s` or `1m`. Keep it below the kill timeout of your orchestrator. |

## The request

If you want to write your own uploader, this is the request. It is the `IngestInvocation` method of
`synq.ingest.dbt.v1.DbtService` in [getsynq/api](https://github.com/getsynq/api), as JSON:

```http
POST https://developer.synq.io/api/ingest/dbt/v1/invocation
Authorization: Bearer st-...
Content-Type: application/json
Content-Encoding: gzip

{
  "artifacts": [
    {"manifestJson": "<base64 of manifest.json>"},
    {"runResultsJson": "<base64 of run_results.json>"}
  ],
  "args": ["build"],
  "exitCode": 0,
  "stdOut": "<base64 of the dbt output>",
  "environmentVars": {"AIRFLOW_CTX_DAG_ID": "..."},
  "gitContext": {"cloneUrl": "...", "branch": "...", "commitSha": "..."},
  "uploaderVersion": "my-uploader/1.0"
}
```

`Content-Encoding: gzip` is optional. A manifest compresses to about an eighth of its size.

## Tests

```shell
cd python
python -m unittest -v
```

## License

Apache License 2.0. See [LICENSE](../LICENSE).
