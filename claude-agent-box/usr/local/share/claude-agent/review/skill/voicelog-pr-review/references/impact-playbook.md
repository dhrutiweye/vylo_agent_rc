# Impact playbook

> On the review box (`PR_STACK_PROJECT=prreview`): use the box-mode mapping in `UNATTENDED.md` (`vylo-dev-*` is `prreview-*`, ports 1808x are 2808x, baseline 18090 is 28090, no `baseline-dir`).

"Impact" means: what is different for users and for the people running the service once this
PR is live, including on a bad day. Pick the probes the diff calls for; a two-line fix needs
one or none, a new collection on a hot path needs most of them.

Report every impact as one row:

| Scenario | Before | After | Who feels it | Severity | Measured? |
|---|---|---|---|---|---|
| Mongo unreachable | `/info` 30.1 s | 60.1 s | every app launch (individual) | medium | yes, vs merge-base |

"Before" comes from the baseline (`pr-stack.sh baseline <N>`, port 18090). Without a baseline
you can say what happens, not whether the PR made it worse. On #745 the first draft claimed
"it used to need no Mongo at all" from reading the code; the baseline run then gave the real
numbers (0.03 s → 30.1 s on one path, 30.2 s → 60.1 s on the other).

## How to choose

| The diff adds or changes… | Run |
|---|---|
| a call to Mongo / Postgres / Redis / heimdall / Kafka / S3 / an external API on a request path | 1, 2 |
| a write (new collection, upsert, counter) | 2, 3, 4 |
| an index, backfill, migration or any manual step | 4 |
| a response field, endpoint, message field | 5 |
| a flag, default or config value | 5, 6 |
| a consumer, scheduler, background job | 3, 6, 7 |
| anything on `/info`, `/feature`, login or upload | 1, 2 (these run on every app launch or recording) |

## 1. A dependency is down or slow

For each dependency the new code touches on a request path:

```bash
$S/api.sh jwt GET /api/v1/<endpoint>                                   # warm, normal time
$S/dep-down.sh vylo-dev-mongo-1 -- $S/api.sh jwt GET /api/v1/<endpoint>
BASE=http://localhost:18090/web $S/dep-down.sh vylo-dev-mongo-1 -- $S/api.sh jwt GET /api/v1/<endpoint>
```

Record: status, seconds, whether the response is still correct, and the warnings logged (they
show which call waited). Containers: `vylo-dev-mongo-1`, `vylo-dev-postgres-1`,
`vylo-dev-redis-1`, `vylo-dev-kafka-1`, `voicelog-dev-heimdall-1`, `stt-dev-api-1`.

Things to know:
- The Mongo driver waits 30 s (server selection) before failing. "Best effort, never fails the
  request" can be true and still add 30 s, which the app will not wait for. Each extra Mongo
  call on a path adds another 30 s.
- `docker stop`, not `docker pause` (a paused container holds the socket open and the request
  hangs until unpause).
- Also simulate "the data is there but unreadable" (a wrong-typed field in one test row) when
  the code promises to tolerate a failed read.

## 2. Cost on the normal path

How many extra reads and writes does one request make now?

```bash
$S/mongo.sh 'db.setProfilingLevel(2)'
$S/api.sh jwt GET /api/v1/<endpoint>
$S/mongo.sh 'db.system.profile.find({ns:/<collection>$/},{op:1,"command.find":1,"command.findAndModify":1,"command.update":1,nModified:1}).sort({ts:1}).forEach(o=>print(JSON.stringify(o)))'
$S/mongo.sh 'db.setProfilingLevel(0)'
```

- Repeat the request: does the second call still write? A "throttled" write should show reads only.
- Is the read indexed in a tenant where nobody has run the index script yet?
- Multiply by how often the endpoint is called (every launch? every recording?) for a write
  rate and row growth per day. State the assumption.

## 3. Races and duplicates

```bash
# reset the state for one user, then:
$S/burst.sh 20 jwt GET /api/v1/<endpoint> -H 'X-APP-PLATFORM: mac'
$S/mongo.sh 'print(db.<collection>.countDocuments({employee_id:"<id>"}))'
```

Run at least 20 rounds, with and without the unique index. On #745 the duplicate showed in 1
round of 25: one clean round proves nothing. Report it as a stress result, not a production
rate. Then check what a duplicate breaks later (there it made the backfill fail).

## 4. Rollout, data and rollback

- **Order.** What must happen before the deploy, what after? Is there a window where the code
  is live but the index or backfill is not? What goes wrong in that window?
- **Scripts.** Run as the header says, on the tenant DB; run twice and diff a full dump
  (including `_id`); run against a DB that is not a tenant DB; run with dirty data (duplicates,
  missing fields).
- **Per tenant?** A manual step per tenant database is a step someone will forget for one tenant.
- **Rollback.** If the PR is reverted after data is written, is anything left behind that
  breaks the old code or a later re-deploy?
- **Old data.** Do rows written before this PR still read correctly (missing field, old type)?

## 5. Contract and compatibility

- Additions only? Diff `web/openapi/web.json` against master; regenerate it and compare.
- What does an **old app build** do with the new field, and a **new app build** against an old
  backend? Absent vs `null` vs `false` are three different answers; check the app PR's parser.
- Timestamps: ISO strings with `Z` or epoch numbers in the real response?
- Who reads each new field? (No reader → recommend dropping it.)
- Permissions on a new endpoint: call it with a token that lacks the action, and as a second
  individual for someone else's resource (expect 403/404, not data).

## 6. Flags and config

- Default when the key is absent, and who that turns the feature on for.
- Flip it and re-request: immediate, or cached? Try a wrong-typed value (`"false"` string).
- A new required config value with no default will stop every service that lacks it from
  booting (this broke the local harness three times). Check stage and prod property files
  both set it.

## 7. Background work

- What triggers it, how often, on how many pods? Is there a lock so it runs once?
- What bounds one run (max rows, timeout), and what happens to a poison item?
- Does it publish anything users see (push, email)? Can it fire twice?

## Severity, plainly

- **High**: wrong data shown or lost, a user-facing endpoint fails or hangs on a normal day,
  something irreversible.
- **Medium**: only on a bad day (dependency down, burst) or an ops step that can be forgotten;
  or a real cost with no benefit.
- **Low**: wording, an unused field with small cost, a doc mismatch.
