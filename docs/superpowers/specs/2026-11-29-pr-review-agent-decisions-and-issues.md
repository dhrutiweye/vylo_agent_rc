# PR review agent: decisions and the issues to expect

A short companion to `2026-11-29-pr-review-agent-design.md` · 29 Nov 2026 · nothing built yet

## What it does, in one line

Colleagues ask through the box (priority 1), or GitHub names `dhrutiweye` as a reviewer (checked every 30 minutes).
The agent then reviews and tests the PR on the box, one at a time, and posts the review under Dhrutiman's name. It
approves only when he replies "approve N" in Chat.

## Decisions Dhrutiman made

| # | Decision |
|---|---|
| D1 | The review is posted alone. Approval only on his Chat yes |
| D2 | Big design decisions are put to the author as questions, never as his ruling. His yes is the ruling |
| D3 | Only a **breaking** contract change needs frontend approval. An added field does not |
| D4 | A blocker → the agent posts "request changes" by itself |
| D5 | Tests run on the box, one review at a time, capped, core services only |
| D6 | A dedicated review runner, a fresh session per PR and commit |
| D7, D10 | "approve N" overrides any blocker, including a missing frontend approval, after one confirmation |
| D8 | Stack trouble → a reading-only review, marked "not run on the stack" |
| D9 | Two triggers: colleague asks through the box first, then GitHub requests that name him. Team-only requests do not count |
| — | **No daily cap.** The box's own limits decide how much runs |

## Decisions Claude made (correct any)

| # | Decision | Why |
|---|---|---|
| C1 | The review session runs as a separate user (`dhrutiman-review`) with **no** GitHub, Jira or LiteLLM token. A runner under his own user posts reviews and approves | The guard only matches command text, and the PR's own code runs during a review |
| C2 | No real API keys on the box. Core stack only, with dummy keys | Colleagues in the `docker` group could read them, and AudioVerse bills the production LLM |
| C4 | The Chat message carries the whole decision. The full report stays on the box | No new integration such as Drive or Confluence |
| C5 | Hitting a Claude usage limit or an expired sign-in pauses the queue. Nothing is lost | Reviews must not fail halfway for account reasons |
| C8 | Polling GitHub, not webhooks | The box sits behind the bastion, and a webhook would need a public way in |
| — | Every JVM in the stack gets an explicit memory cap | Without one, four JVMs could size themselves to claim the whole 15 GB box |

## How much the box can carry

Measured on 29 Nov 2026: 4 vCPU, 15.4 GB RAM, colleague agents at 6.0 GB now and 9.7 GB at their 24-day peak.
One review is estimated at about 6.5 GB.

- **At most 1 review at a time.** Two never fit in memory, and two builds would stall every colleague on 4 vCPUs.
- **About 24–48 reviews a day** if the queue never empties, at 30–60 minutes a run (estimated).
- **Demand today is about 3–5 runs a day** (1.6 new PRs a day plus re-reviews). That is 10–20% of capacity.

## Issues we may face with this design

Most serious first.

1. **A malicious PR could reach his tokens.** The stack needs Docker, and Docker access is effectively root on the
   box. C1 stops the model and ordinary PR code from posting or approving. It does not stop a PR written to break
   out through Docker. Every colleague has the same exposure today. The fix later is rootless Docker or a separate
   review machine.
2. **The test stack may not start without real keys.** This is unverified. If the core services need real S3 or
   other keys, every review is reading-only, and the "run it and measure" value is gone. Checking this is build
   step 0.
3. **"approve N" is a merge.** One approval merges to master. With D7 and D10 he can also override a blocker or a
   missing frontend approval, so a quick yes in Chat merges code he has not read in full.
4. **His Claude usage is shared.** With no cap, a busy day of reviews draws on the same subscription as his own
   agent. Both pause together when the limit is hit.
5. **The box slows down for colleagues.** A review build takes all 4 vCPUs for several minutes. At the agents'
   memory peak a review cannot start and waits. Seven colleagues are already above the 3–5 the box was sized for.
6. **A second Claude sign-in is needed.** The review user needs credentials on his subscription, and they expire
   about weekly. How to sign it in and keep it fresh is unsolved.
7. **Reviews can lag.** A GitHub-only request waits up to 30 minutes for the poll, plus the queue, plus 30–60 minutes
   to run. Only colleague asks through the box start at once.
8. **A blocked PR stays held.** After "request changes", a clean re-review posts only a comment. The PR stays held
   until his "approve N". That is intended, but authors may read it as the agent being stuck.
9. **The harness drifts.** The box's copy of the test harness must track the Mac one, or reviews fail for harness
   reasons. Those failures are labelled as harness, never as PR findings.
10. **Frontend approval is undesigned.** A breaking change is held until he overrides it, because there is no
    frontend sign-off path yet.
