# Running a PR on the local stack

Everything here was learned the hard way on #745 (18 Nov 2026). Read it before `pr-stack.sh up`.

## Where things are

| Thing | Path |
|---|---|
| voiceLog (for `gh`, fetch, worktrees) | `~/Documents/code/vylo/voiceLog` |
| Harness | `~/Documents/code/server/vylo-dev-env` (`.env` holds real keys: never print it) |
| stt-platform the harness builds | `~/Documents/code/server/stt-platform` → symlink to `~/Documents/code/vylo/stt-platform` |
| AudioVerse | `~/Documents/code/python/AudioVerse` (often on a feature branch; `pr-stack.sh` builds from a detached `origin/master` worktree instead) |
| Build worktrees, overrides | `~/.cache/vylo-pr-review/` (removed by `pr-stack.sh down`) |
| Drafts | `~/Documents/code/vylo/drafts/week-<Monday>/` |

Ports: web `18080/web`, admin `18081/admin`, heimdall `18082/ums`, baseline web `18090/web`,
stt api `8000`, kafka-ui `8088`. Mongo tenant DB `vylo_tenant_te000`; Postgres `vylo_master`.

## The individual tenant

- TE000 is the Individuals tenant in web, heimdall, admin (`app.individual-tenant=TE000`) and
  AudioVerse (`INDIVIDUAL_TENANT=TE000`).
- Any new address logging in by email code on TE000 is signed up as a USER persona:
  `login.sh pr<N>-a@example.test <file>`. Use fresh addresses per PR so earlier test data
  cannot leak into a result.
- `test@wheelseye.com` is the old EMPLOYEE seed. Use it only when the PR changes the employee path.
- The token's `employeeId` is the key recordings are stored under (`unprocessed_calls.employee_id`).

## Traps

**Disk.** The Mac runs close to full. Colima's VM disk lives on it, and when the host hits 0 GB
the VM's filesystem breaks (`input/output error` from `docker images`, healthchecks failing).
`pr-stack.sh` refuses to build under 10 GB free. To recover: free space, `colima stop && colima
start`, `docker builder prune -af`, `colima ssh -- sudo fstrim -av` (the trim is what hands
space back to macOS). Volumes survive a restart. Never build two things at once.

**zsh.** The Bash tool runs zsh, which does not split `$VAR` into words, so
`I="docker compose --env-file .env"; $I up` fails with "command not found". Put multi-step
compose work in the bundled scripts or in `bash <<'BASH' … BASH`.

**`docker compose run` eats stdin.** Inside a heredoc script it swallows the remaining lines,
and the script silently stops. Always `</dev/null` (the scripts do).

**Maven.** Use plain `mvn`, with `-am`:
- `./mvnw` fails compiling `commerce` (`TypeTag :: UNKNOWN`, a Lombok/JDK mismatch).
- `make test MODULE=web` runs `-pl web` without `-am` and compiles against a stale `core` jar
  left in `~/.m2` by another worktree: dozens of unrelated compile errors.

```bash
cd ~/.cache/vylo-pr-review/voiceLog-pr<N>
mvn -q -pl web -am test -Dsurefire.failIfNoSpecifiedTests=false                # unit suite
export DOCKER_HOST=unix://$HOME/.colima/default/docker.sock TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock TESTCONTAINERS_RYUK_DISABLED=true
mvn -B -q -pl web -am verify -Pintegration-tests -Dmaven.test.failure.ignore=true -Dtest=NONE \
  -Dsurefire.failIfNoSpecifiedTests=false '-Dit.test=com/wheelseye/voiceLog/web/**/*IT' -Dfailsafe.failIfNoSpecifiedTests=false
```

- Count results from `target/{surefire,failsafe}-reports/TEST-*.xml` by `<testcase` /
  `<failure` / `<error`. The suite header's `tests=` is 0 for classes with `@Nested`.
- `-Dmaven.test.failure.ignore=true` is needed because `commerce`'s ITs (pulled in by `-am`)
  fail locally on Postgres auth. Then read the web reports for the real answer.
- `RefusalCoverageIT` only means something when every web IT runs; alone it lists endpoints
  other ITs cover.
- `make openapi MODULE=web` = `-Dit.test=OpenApiSpecIT -Dopenapi.write=true`, then `git status`.

**Service logs are files inside the container**, not `docker logs`:
`docker exec voicelog-dev-web-1 sh -c 'ls -t /data/voiceLogWeb/*server.log | head -1'`.
For a container that exited: `docker export <c> | tar -t | grep server.log`, then `docker cp`.
Grep `Caused by` for a boot failure. Note the line count before a request and read only the
lines after it.

**Mongo.** Always through `mongo.sh` (inside the container). The server is standalone, so some
mongosh helpers print "does not support retryable writes" after the write has already applied;
check the result, do not assume failure. There is no auto index creation: `@Indexed` on a model
is declarative, and an index exists only if a script or a person made it.

**Images.** Tag PR builds `:pr<N>` only. `:dev` is what a plain `make up` runs.

## The full pipeline (`up <N> --full`)

Needed only when the PR touches recording upload, STT registration, transcript or summary.

- Login → upload → transcript works locally (ElevenLabs; costs a few cents per run).
- ElevenLabs webhooks cannot reach a laptop: `pr-stack.sh` starts stt with
  `ELEVENLABS_USE_WEBHOOKS=false`.
- The stt API also hosts the live-transcript gateway and refuses to start without its settings;
  the harness has labelled placeholders. Live transcript itself does not work locally.
- **Summary does not complete locally** as of 18 Nov: `.env`'s `LITE_LLM_API_KEY` is a staging
  key, AudioVerse's model ids match only the production gateway, so prod answers 401 and
  staging 403. It needs a production LiteLLM key, which bills production. Report the summary
  step as "not run, environment" unless the PR is about summaries; then ask the user for the key.
- AWS: `bash seed/refresh-aws.sh` in the harness (silent while the SSO session is valid).
  Uploads go to the shared staging bucket `weye-stage-2`.
- The harness script: `bash smoke/e2e-test.sh` (logs in as an individual; exits if the persona
  is not USER). It waits ~5 minutes for a summary before printing FAIL.

## When current master will not boot

It has happened three times: master added a required config value the harness lacked. Read the
`Caused by` line, add the value to `config/<svc>-application-dev.properties` (or, for a
one-off, a compose override with `SPRING_APPLICATION_JSON`; map keys keep their case there,
unlike `VOICELOG_X_Y` env names), and list it in the report under "Harness". The harness
checkout often has someone's uncommitted edits: do not commit there without the user's say.

## Cleaning up

`pr-stack.sh down <N>` stops everything (volumes kept), removes worktrees and `:pr<N>` images.
Also: drop test-only collections, unset flags you set, set the Mongo profiler back to 0, delete
token files. Local sign-ups and test calls can stay; list them in the report.
