# synq-dbt

`synq-dbt` is a command line tool for [Coalesce Quality](https://www.synq.io) (formerly SYNQ). It runs dbt Core and uploads the dbt artifacts to Coalesce Quality.

Use `synq-dbt` if you run dbt Core on Airflow, Dagster, Kubernetes or a similar orchestrator. If you use dbt Cloud, add the dbt Cloud integration in Coalesce Quality: Settings → Integrations → Add Integration → dbt Cloud. You do not need `synq-dbt` for dbt Cloud.

The binary and the API endpoints still use the SYNQ name from before the rename. The environment variables have new `QUALITY_*` names. The old `SYNQ_*` names still work, see [Environment variables](#environment-variables).

# Upload with Python, without the binary

If you cannot run a binary, for example in a Microsoft Fabric or Databricks notebook, use the Python uploader in [`python/`](python/README.md). It sends the same data with one HTTPS POST. It uses only the Python standard library and runs on Python 3.8 and later:

```python
from coalesce_quality_dbt import upload_dbt_artifacts

upload_dbt_artifacts(token=token, project_dir="/path/to/dbt/project")
```

# How it works

`synq-dbt` wraps the `dbt` command. All arguments go to `dbt` without changes:

| Before | After |
| --- | --- |
| `dbt run --select finance --threads 5` | `synq-dbt run --select finance --threads 5` |
| `dbt test --select reports` | `synq-dbt test --select reports` |
| `dbt build` | `synq-dbt build` |

`synq-dbt` works with every dbt version. It runs the `dbt` binary that is installed on your system.

For each run, `synq-dbt` does these steps:

1. It starts `dbt` with your arguments. The dbt output goes to your terminal without changes, and `synq-dbt` also keeps a copy of it.
2. It records the exit code of `dbt`.
3. It reads the dbt artifacts from the target directory (see [Target directory](#target-directory)).
4. It uploads the artifacts, the dbt output, the exit code and the run context to Coalesce Quality.
5. It exits with the exit code of `dbt`.

The upload does not change the result of your dbt run. If the upload fails, `synq-dbt` writes a warning to the log and still exits with the exit code of `dbt`. If `QUALITY_TOKEN` is not set, `dbt` runs as usual and `synq-dbt` skips the upload.

## Collected data

`synq-dbt` reads these [dbt artifacts](https://docs.getdbt.com/reference/artifacts/dbt-artifacts). If a file is missing, empty or not valid JSON, `synq-dbt` skips it.

| File | Purpose |
| --- | --- |
| `manifest.json` | The structure of the dbt project |
| `run_results.json` | The status of each executed node |
| `catalog.json` | The full schema of the tables in the data warehouse (written by `dbt docs generate`) |
| `sources.json` | The dbt source freshness results (written by `dbt source freshness`) |

`synq-dbt` also sends this data with each upload:

- The dbt arguments, the exit code, and the dbt stdout and stderr.
- The git context of the current directory: branch, commit SHA and the URL of the `origin` remote. `synq-dbt` collects it only if `git` is installed.
- The Airflow context, if the `AIRFLOW_CTX_*` variables are set (see [Airflow](#airflow)).
- The `synq-dbt` version.

`synq-dbt` does not send other environment variables.

## Target directory

`synq-dbt` reads the artifacts from the dbt target directory. It finds the directory from these sources, in this order:

1. The `QUALITY_TARGET_DIR` environment variable.
2. The `--target-path` argument of the dbt command (only when `synq-dbt` runs dbt).
3. The `DBT_TARGET_PATH` environment variable.
4. The `target-path` setting in `dbt_project.yml` in the current directory.
5. `target` (the dbt default).

## Cancellation

If `synq-dbt` receives `SIGINT`, `SIGTERM` or `SIGQUIT`, it sends `SIGINT` to the dbt process group. dbt then stops its work and cancels the running warehouse queries (for example, in Snowflake). If dbt is still running after the grace period, `synq-dbt` sends `SIGKILL` to the process group. The default grace period is 15 seconds. Set `QUALITY_DBT_CANCEL_GRACE_PERIOD` to change it.

## Upload retries

Each upload attempt has a timeout of 30 seconds. If an attempt fails, `synq-dbt` tries again after 5, 10 and 15 seconds. After 4 failed attempts, `synq-dbt` writes an error to the log and exits with the exit code of `dbt`.

# Configuration

## Environment variables

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `QUALITY_TOKEN` | Yes | — | The API token. It starts with `st-`. See [Token](#token). |
| `QUALITY_API_ENDPOINT` | No | `https://developer.synq.io/` | The API endpoint of your region. See [Regional API endpoints](#regional-api-endpoints). |
| `QUALITY_DBT_BIN` | No | `dbt` | The name or path of the dbt binary that `synq-dbt` starts. |
| `QUALITY_TARGET_DIR` | No | auto-detected | The directory with the dbt artifacts. It has priority over all other sources, see [Target directory](#target-directory). |
| `QUALITY_DBT_CANCEL_GRACE_PERIOD` | No | `15s` | The time that dbt has after `SIGINT` to stop and clean up, before `synq-dbt` sends `SIGKILL` to the process group. Use a Go duration string, for example `10s`, `1m` or `500ms`. Keep this value below the kill timeout of your orchestrator. The Airflow `killed_task_cleanup_time` default is 60s. The Kubernetes `terminationGracePeriodSeconds` default is 30s. |
| `DBT_TARGET_PATH` | No | — | The dbt target directory, as dbt reads it. `synq-dbt` also uses it, see [Target directory](#target-directory). |
| `AIRFLOW_CTX_*` | No | — | The Airflow context. See [Airflow](#airflow). |

Each `QUALITY_*` variable has an old name with the `SYNQ_` prefix, for example `SYNQ_TOKEN` for `QUALITY_TOKEN`. `synq-dbt` still reads the old names, so you do not have to change existing setups. If both names are set, the `QUALITY_*` name has priority. Use the `QUALITY_*` names for new setups.

## Token

You need a token to upload data. To create a token, go to Settings → Integrations → dbt Core in Coalesce Quality. The token starts with `st-`.

The token identifies your workspace. Keep it secret, for example in the secret store of your orchestrator.

## Regional API endpoints

The default endpoint is the EU region. If your workspace is in a different region, set `QUALITY_API_ENDPOINT`:

| Region | `QUALITY_API_ENDPOINT` |
| --- | --- |
| EU (default) | `https://api.eu.synq.io` |
| US | `https://api.us.synq.io` |
| Australia | `https://api.au.synq.io` |

`https://developer.synq.io` is an older name of the EU endpoint. It goes to the same servers, and it is the default.

```bash
export QUALITY_API_ENDPOINT=https://api.us.synq.io
```

`synq-dbt` sends one gRPC request for each run. If your network has an egress firewall, allow traffic to port 443 of the endpoint for your region.

# Commands

## Wrap a dbt command

```shell
synq-dbt <dbt arguments>
```

`synq-dbt` passes all arguments to dbt. See [How it works](#how-it-works).

## Upload existing artifacts

Use `synq_upload_artifacts` to upload artifacts that dbt has already written. This command does not run dbt.

```shell
synq-dbt synq_upload_artifacts [--token <token>] [--dbt-log-file <path>]
```

| Flag | Purpose |
| --- | --- |
| `--token` | The API token. If you set it, `synq-dbt` uses it instead of `QUALITY_TOKEN`. The old name `--synq-token` still works. |
| `--dbt-log-file` | A file with the dbt output. `synq-dbt` uploads its content as the dbt stdout. |

This command does not get the dbt arguments, so it cannot read `--target-path`. To use a target directory that is not the default, set `QUALITY_TARGET_DIR` or `DBT_TARGET_PATH`.

Example:

```shell
export QUALITY_TOKEN=<your-token>
dbt build | tee dbt.log
synq-dbt synq_upload_artifacts --dbt-log-file dbt.log
```

# Installation

Download the binary for your platform from [GitHub releases](https://github.com/getsynq/synq-dbt/releases):

| Platform | File |
| --- | --- |
| Linux, x86-64 | `synq-dbt-amd64-linux` |
| Linux, ARM64 | `synq-dbt-arm64-linux` |
| macOS, Intel | `synq-dbt-amd64-darwin` |
| macOS, Apple silicon | `synq-dbt-arm64-darwin` |

The examples below use `synq-dbt-amd64-linux`. Replace the file name if you use a different platform.

## Linux

1. Download the binary:

   ```shell
   VERSION=v2.1.0
   wget -O ./synq-dbt https://github.com/getsynq/synq-dbt/releases/download/${VERSION}/synq-dbt-amd64-linux
   chmod +x ./synq-dbt
   ```

2. Move the binary to a directory in your `$PATH`:

   ```shell
   mv synq-dbt /usr/local/bin/synq-dbt
   ```

## macOS

Use macOS mainly to test `synq-dbt` locally.

1. Download the binary:

   ```shell
   VERSION=v2.1.0
   wget -O ./synq-dbt https://github.com/getsynq/synq-dbt/releases/download/${VERSION}/synq-dbt-arm64-darwin
   chmod +x ./synq-dbt
   ```

2. Move the binary to a directory in your `$PATH`:

   ```shell
   mv synq-dbt /usr/local/bin/synq-dbt
   ```

3. Set the token in the current shell:

   ```shell
   export QUALITY_TOKEN=<your-token>
   ```

4. Make sure that `synq-dbt` finds dbt:

   ```shell
   synq-dbt --version
   ```

   The output is similar to this:

   ```shell
   07:04:54  synq-dbt processing `dbt --version`
   Core:
     - installed: 1.2.0
     - latest:    1.3.0 - Update available!
   ...
   ```

Before you test locally, delete the `target/` directory. If you do not delete it, `synq-dbt` can upload old artifacts.

## Docker

Add these lines to your Dockerfile:

```dockerfile
ARG VERSION=v2.1.0
RUN wget -O /usr/bin/synq-dbt https://github.com/getsynq/synq-dbt/releases/download/${VERSION}/synq-dbt-amd64-linux
RUN chmod +x /usr/bin/synq-dbt
```

# Orchestrators

## Airflow

This section shows two common setups:

1. [DockerOperator or KubernetesPodOperator](#airflow-with-dockeroperator-or-kubernetespodoperator)
2. [The airflow-dbt plugin](#airflow-with-the-airflow-dbt-plugin)

If your setup is different, contact us and we will help.

### Airflow context

Set the `AIRFLOW_CTX_*` variables to link each dbt run to its Airflow DAG run.

| Variable | Status | Purpose |
| --- | --- | --- |
| `AIRFLOW_CTX_DAG_ID` | Required | Set all three together. If one is missing, Coalesce Quality does not link the run to Airflow. |
| `AIRFLOW_CTX_TASK_ID` | Required | |
| `AIRFLOW_CTX_DAG_RUN_ID` | Required | |
| `AIRFLOW_CTX_TRY_NUMBER` | Recommended | Tracks retries. The default is 1. |
| `AIRFLOW_CTX_DAG_OWNER` | Optional | Extra metadata for debugging and audit. |
| `AIRFLOW_CTX_EXECUTION_DATE` | Optional | Extra metadata for debugging and audit. |

`BashOperator` sets these variables automatically. For other operators, and for tasks that run in a container, pass them explicitly, as the examples below show.

### Airflow with DockerOperator or KubernetesPodOperator

1. In Airflow, create a variable `QUALITY_TOKEN` with your token as the value.
2. Install `synq-dbt` in the Docker image that the operator runs (see [Docker](#docker)).
3. Change the command from `dbt` to `synq-dbt`. Do this in the Docker entrypoint or in the operator.
4. Pass the token and the Airflow context to the container.

`KubernetesPodOperator` example:

```python
KubernetesPodOperator(
    ...
    env_vars={
        "QUALITY_TOKEN": Variable.get("QUALITY_TOKEN"),
        # Required: link the dbt run to the Airflow DAG run
        "AIRFLOW_CTX_DAG_ID": "{{ dag.dag_id }}",
        "AIRFLOW_CTX_TASK_ID": "{{ task.task_id }}",
        "AIRFLOW_CTX_DAG_RUN_ID": "{{ dag_run.run_id }}",
        "AIRFLOW_CTX_TRY_NUMBER": "{{ task_instance.try_number }}",
        # Optional: extra metadata
        "AIRFLOW_CTX_DAG_OWNER": "{{ dag.owner }}",
        "AIRFLOW_CTX_EXECUTION_DATE": "{{ execution_date }}",
    },
    cmds=["synq-dbt"],
    arguments=["test"],
)
```

`DockerOperator` example. It uses the `environment` parameter:

```python
DockerOperator(
    ...
    environment={
        "QUALITY_TOKEN": Variable.get("QUALITY_TOKEN"),
        # Required: link the dbt run to the Airflow DAG run
        "AIRFLOW_CTX_DAG_ID": "{{ dag.dag_id }}",
        "AIRFLOW_CTX_TASK_ID": "{{ task.task_id }}",
        "AIRFLOW_CTX_DAG_RUN_ID": "{{ dag_run.run_id }}",
        "AIRFLOW_CTX_TRY_NUMBER": "{{ task_instance.try_number }}",
        # Optional: extra metadata
        "AIRFLOW_CTX_DAG_OWNER": "{{ dag.owner }}",
        "AIRFLOW_CTX_EXECUTION_DATE": "{{ execution_date }}",
    },
)
```

### Airflow with the airflow-dbt plugin

1. Install `synq-dbt` on the Airflow workers (see [Linux](#linux)).
2. Set `dbt_bin='synq-dbt'` on each `Dbt*Operator`.
3. Give the token to the operator:
   - If your `airflow-dbt` version has the `env` argument, use it:

     ```python
     dbt_run = DbtRunOperator(
         env={
             "QUALITY_TOKEN": Variable.get("QUALITY_TOKEN"),
         },
         dbt_bin='synq-dbt',
         ...
     )
     ```

   - If it does not have the `env` argument, set `QUALITY_TOKEN` on the Airflow workers. The `env` argument comes from [this pull request](https://github.com/gocardless/airflow-dbt/pull/60), which is not in a PyPI release.

## Dagster

1. Add the token to the `.env` file in the root directory of your project:

   ```
   QUALITY_TOKEN=<your-token>
   ```

2. In `definitions.py`, set `synq-dbt` as the dbt executable:

   ```python
   resources={
       "dbt": DbtCliResource(dbt_executable='synq-dbt', project_dir=os.fspath(dbt_project_dir)),
   }
   ```

3. Make sure that `synq-dbt` finds the artifacts. Dagster can write the artifacts to a different directory for each run. If Dagster passes the directory with `--target-path` or `DBT_TARGET_PATH`, `synq-dbt` finds it automatically. If not, set `QUALITY_TARGET_DIR`, or set a fixed `target_path`:

   ```python
   @dbt_assets(manifest=dbt_manifest_path)
   def jaffle_shop_dbt_assets(context: AssetExecutionContext, dbt: DbtCliResource):
       dbt_target_path = Path('target')
       yield from dbt.cli(["build"], target_path=dbt_target_path, context=context).stream()
   ```

# FAQ

### Which dbt version does `synq-dbt` run?

The version that is installed on your system. `synq-dbt` works with all dbt versions. To use a dbt binary that is not on `$PATH`, set `QUALITY_DBT_BIN`.

### Which network requests does `synq-dbt` make?

One gRPC request for each run, to the endpoint in `QUALITY_API_ENDPOINT`. The request contains the dbt artifacts, the run data and the token. If an attempt fails, `synq-dbt` tries again, see [Upload retries](#upload-retries).

### How large is the request?

The request is about as large as all the dbt artifacts together. `manifest.json` is usually the largest file. The size is usually between a few MB and some tens of MB. If your network limits the request size, allow large requests to the endpoint.

### When does the data show in Coalesce Quality?

Usually within a few minutes after the upload.

### Can a failed upload fail my dbt run?

No. `synq-dbt` always exits with the exit code of `dbt`.

# License

Apache License 2.0. See [LICENSE](LICENSE).
