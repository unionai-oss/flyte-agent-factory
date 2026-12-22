# Gemini git and SSH environment parity

Issues: unionai-oss/flyte-agent-factory#203 (Gemini sessions start without the factory's git/SSH
environment) and #202 (the fail-to-pass gate reports `pytest is not installed` for a project with no `.venv`).

## What the engine does

- `_gemini_credentials.process_env` keeps `GIT_SSH_COMMAND` (the deploy key `_git.install_deploy_key`
  wrote, by path, with `StrictHostKeyChecking=accept-new`) and sets `AGENT_FACTORY_BASE` to the pod's real
  base. The CLI keeps its temporary `HOME` for the Gemini login, while git and the factory's own commands it
  runs (`delegate`, `ask-human`, `flyte-note`) find the workspace, the state cache and the key under the
  real base, not under that temporary home.
- The Gemini coordinator starts in `_session_config.WORKSPACE`, as a Claude coordinator does.
- The sub-agent pod mounts the state store's deploy key when Gemini is deployed. A Gemini delegate leases
  its account in the state store, and fetches the state branch with that key. Profiles without `[gemini]`
  do not mount it.
- The fail-to-pass gate resolves pytest from the project's `.venv`, then the gate's interpreter when it
  has pytest, then the `pytest` on PATH (`/opt/gate-tools/bin` in the image), which is where the Python
  test rule finds it. No pytest anywhere is a harness fault (a gate tooling error), not a project
  failure; when the project's own `.venv` lacks pytest, the message names that `.venv`.

Not addressed: the "sandbox server connection reset by peer" in #203. No factory component goes by that
name; it is most likely the `agy` CLI's own tool server, and needs a live run to diagnose.

## Verifying live

The environment and the gate are verified live in the session pod and its image (steps 2, 3 and 5, at
the level named in each). Every step that needs the `agy` CLI signed in waits on a deployment of this
engine to a factory with a Gemini login, and is NOT RUN.

Two probe scripts, run from `/tmp` against this engine's `src/` and against the import base's, give the
live results below. Probe B builds the env with `_gemini_credentials.process_env(os.environ, <temporary
home>)` and runs real git against the workspace's remote with only that env; probe A runs
`_gate_tests.fail_to_pass` on a throwaway stdlib-only project under the image's `/opt/venv/bin/python`.

1. **Coordinator `pwd` prints `/home/flyte/state/workspace`: NOT RUN.**
   - Tried: `agy` 1.5.16 (`/opt/antigravity/agy`), started from the session pod with a temporary home
     and `-p "Reply OK"`, ends `"status":"ERROR","error":"authentication failed or timed out"`.
   - Missing: a Gemini login. The supervisor withholds it from sessions, and the running factory executes
     its deployed engine, not this branch.
   - Runnable when: this engine is deployed and the `gemini-smoke` project is rerun with policy
     `COORDINATOR_ENGINE=gemini` and `DELEGATE_ENGINE=gemini`; or a one-off child action with the login
     mounted, on the pattern of `scripts/gemini_live_smoke.py`, is authorized by the owner.
2. **Env echo: live at the env level.** Probe B in the session pod, this engine:
   `HOME is the temporary home: True`; `GIT_SSH_COMMAND verbatim: True | -i key path: True |
   accept-new: True`; `AGENT_FACTORY_BASE: /home/flyte`; `WORKSPACE: /home/flyte/state/workspace`.
   With the import base's source the same probe prints `GIT_SSH_COMMAND verbatim: False` and
   `AGENT_FACTORY_BASE: None`.
   The same `echo` from inside a signed-in coordinator is NOT RUN.
   - Tried: `agy` from the session pod, which stops at sign-in (step 1).
   - Missing: a Gemini login and this engine deployed.
   - Runnable when: as step 1.
3. **Fetch and push: live at the env level.** With only the env `process_env` returns, `git ls-remote
   --exit-code origin refs/heads/factory-state/...` and `git push --dry-run origin
   HEAD:refs/heads/factory/<project>` both exit 0 against the real remote. With the import base's
   source both exit 128, `Permission denied (publickey)`.
   The same fetch and push from inside a signed-in coordinator is NOT RUN.
   - Tried: `agy` from the session pod, which stops at sign-in (step 1).
   - Missing: a Gemini login and this engine deployed.
   - Runnable when: as step 1.
4. **A `delegate` run from the coordinator, then the lease released: NOT RUN.** The expected result: its
   action log shows no `git fetch failed ... Host key verification failed` for the `factory-state/...`
   branch, and `gemini-lease show --account NAME` shows the account free afterwards.
   - Tried: as step 1; a delegate needs a signed-in coordinator to start it.
   - Missing: a Gemini login, and this engine deployed (the sub-agent pod's deploy-key mount is part of
     the deploy).
   - Runnable when: as step 1.
5. **Fail-to-pass on a stdlib project with no `.venv`: live in the image.** Probe A under
   `/opt/venv/bin/python` (no pytest; `/opt/gate-tools/bin/pytest` on PATH): this engine resolves
   `['/opt/gate-tools/bin/pytest']` and returns `0`, `head tests pass; base tests fail`; the import base
   returns `127`, `pytest is not installed`.
   Through the pre-review of a deployed factory it is NOT RUN.
   - Tried: the probe above, the gate's own code under the image's interpreter.
   - Missing: the pre-review runs the deployed engine's gate, not this branch's.
   - Runnable when: this engine is deployed and a stdlib-only project declares DONE.
