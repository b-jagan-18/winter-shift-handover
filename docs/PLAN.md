# Winter Shift Handover: build plan

## Deadline (checked on the site, 17 Dec 2026)

| | |
|---|---|
| Clock started | Thu 17 Dec, 8:00 AM IST |
| Form closes | **Sun 20 Dec, midnight IST** ("Thursday 8 AM to Sunday midnight"; rules page last updated 16 Dec) |
| Our own target | **Everything submitted by Sun 20 Dec, 8:00 AM IST**; the 16 hours after that are buffer only |

Submission = public repo + YouTube demo video **under 3 minutes** (public or unlisted, checked signed out) + short writeup (problem, build, where AWS fits, AI coding tools used). Judges see only these: no live demo. Every feature must appear in the video. Repo history must start after 8 AM 17 Dec (this repo's first commit is on 17 Dec).

Judging: idea and impact · built on AWS · design and usability · execution ("one feature that runs beats five that almost do") · the video.

## Two risks to manage in the pitch

1. **Theme fit.** Shift handover is a year-round problem, so the winter link must be obvious: the issue types are all winter ones (ice, frost, fog, heaters and geysers, frozen pipes, salt and sand supplies), the demo campus is a fictional hill campus in winter, and the video opens on an icy entrance at 6 AM. Say "winter" in the first 10 seconds and the first line of the writeup.
2. **Overlap.** Beacon Night Shift (First Commit winner) is a voice on-call agent. Our difference: shared, persistent memory of *physical winter conditions* across crews, with human-confirmed records and cited answers, not an on-call assistant. Keep "on-call" and "paging" language out.

## Scope

**Core loop (must work in the video):**
1. Report a condition in plain text.
2. Agent drafts a structured record; the worker reviews and confirms (nothing saved before that).
3. Fuzzy place names ("north doors", "entrance by the library") are matched; uncertain matches are shown as choices, never merged silently.
4. Issue timeline (append-only) and open / monitoring / resolved status.
5. Start-of-shift handover: unresolved first (by priority, repeats boosted), recent changes, earlier history, suggested checks.
6. Ask questions; answers come only from saved reports and show them. No record = "I don't have a saved report about that."

**Stretch, only after the core loop is deployed:** AgentCore Memory for learned place names and crew phrasing, voice input, mobile layout polish, location map, end-of-shift auto summary.

## Architecture

```
Browser (static site: frontend/)  --HTTPS-->  API Gateway HTTP API  -->  Lambda (backend/src/wsh)
                                                                          |-- DynamoDB (issues, append-only updates, idempotency keys)
                                                                          |-- Bedrock Converse (draft, handover summary, answers)
                                                                          `-- AgentCore Memory (stretch: learned aliases and context)
```

- `wsh.service` holds all rules; `wsh.api` only routes. The rule-based agent (`RuleBasedLLM`) runs tests, the offline demo, and is the automatic fallback when Bedrock fails.
- Records are the source of truth. The model only drafts; only explicit worker actions change status.
- Grounding: the model may cite only update IDs that retrieval gave it; anything else is dropped, and an answer with no valid citation is replaced by "I don't know".

## Project structure

```
backend/src/wsh/        api.py (Lambda handler, routes) · service.py (core logic) · llm.py (Bedrock + rules)
                        locations.py (place matching) · store.py (memory + DynamoDB) · models.py · seed.py
backend/src/wsh/data/   locations.json (fictional campus) · scenario.json (demo story)
backend/tests/          pytest: locations, service, API, DynamoDB (moto)
frontend/               index.html · app.js · style.css · config.js (API URL)
infra/template.yaml     SAM: HttpApi + Lambda + DynamoDB + Bedrock permission
scripts/local_server.py run everything locally, no AWS needed
docs/PLAN.md            this file
```

## API

| Method and path | Purpose |
|---|---|
| GET /locations | known places and aliases |
| POST /reports/draft `{text}` | draft only, saves nothing |
| POST /updates `{request_id, location_id, category, observation, status, issue_id?, ...}` | confirm and save |
| GET /issues?status= | list |
| GET /issues/{id} | issue + timeline |
| POST /issues/{id}/status `{status, note, request_id}` | mark checked / resolved / reopen |
| POST /handover `{hours or since}` | next-shift handover |
| POST /ask `{question}` | grounded answer + sources |

## Tests and edge cases

Run: `cd backend && ../.venv/Scripts/python -m pytest -q` (53 passing on 17 Dec).

Covered now:
- Place matching: exact alias, case and punctuation, two places in one report (ambiguous), typo (candidate only, never auto-matched), unknown place, "north door" inside "north doors".
- Drafting: fields extracted; nothing saved; links to the open issue at the same place; unknown place asks for location; resolved issue of same kind offered as "reopen"; empty, whitespace, non-string and over-2,000-character text rejected; prompt injection in report text changes no record.
- Saving: new issue; append without overwriting history; double submit with the same request_id saves once; linked issue with a different place rejected; unknown issue 404; bad location, category, status, empty observation, missing request_id rejected; reopening keeps full history.
- Status: resolving twice gives 409; bad status 400; unknown issue 404.
- Handover: resolved excluded; repeat slippery issue first; "treated but back again" and "supplies low" checks; time window splits recent vs history; empty handover invents nothing; bad `since` rejected.
- Questions: cited sources; "still open near the loading bay"; no records gives "I don't know"; a model citing an ID it was not given is rejected.
- HTTP: full loop, 400/404/409/204 codes, invalid JSON body, `hours` out of range.
- Bedrock: throttling or error falls back to rules (and the UI says so); junk category or status from the model is cleaned.
- DynamoDB (moto): seed, query open via GSI, status change, idempotency, ask.

To add (Fri/Sat):
- Bedrock prompts on 15 real-sounding reports: eval set in `backend/eval/bedrock_eval.py` (Hindi-English, no punctuation, two issues in one, injection). Rule-based fallback scores 15/15 (locked into unit tests). Run `python ../eval/bedrock_eval.py` from `backend/src` once Bedrock is allowed (blocked by AWS account verification on 18 Dec; the app falls back automatically, with a 60 s circuit breaker).
- Concurrency (done 18 Dec): optimistic locking with a version number and automatic retry; tested with simulated races, 12 threads, DynamoDB conditional writes (moto), and 6 simultaneous requests against the live API.
- Very long history (100+ updates on one issue) handover stays readable (cap history to latest 3 per issue: done).
- Timezone: times stored UTC, shown IST; a shift crossing midnight.
- Frontend: API down shows a clear message; double-clicking Confirm sends one request_id; HTML in report text is escaped (done with `esc`).
- Load: 200 issues; handover under 3 s.

## Team split

- **Builder (repo owner): all code.** Backend, AI prompts, frontend, AWS deployment, bug fixes. The only person who changes code, so nothing conflicts.
- **Tester: quality and demo data.** Writes realistic reports, tries every edge case on the deployed app, files each bug as a GitHub issue (steps, what happened, what should happen, screenshot). Owns `docs/test-reports.md` and the demo scenario script.
- **Storyteller: video, writeup and submission.** Storyboard, screen recording, voice-over, editing, the writeup, README screenshots, the submission form and the signed-out link check.

Teammates commit their own files (test reports, writeup, screenshots) from their own GitHub accounts, so the repo shows all three working during the event. Add both as collaborators on the repo.

## Schedule

| When | Builder | Tester | Storyteller | Check |
|---|---|---|---|---|
| Thu 17 (today) | Skeleton, core logic, tests (done). Install AWS CLI + SAM, enable a Bedrock model, `sam deploy` once | Run the app locally; write 15 realistic winter reports (mixed Hindi-English, no punctuation, two issues in one, vague times) in `docs/test-reports.md` | Storyboard the video from the script below; collect winter b-roll you own (an icy or foggy path, a crew changing over) | Deployed API returns `/locations` |
| Fri 18 | Bedrock live; tune prompts on the tester's reports; host the frontend; conditional writes; AgentCore Memory (stretch) | Test every edge case in the list above on the deployed URL; file bugs as issues | Draft the writeup (problem, who and why this winter, build, where AWS fits, AI tools used); record a practice run | Full loop works on AWS |
| Sat 19 | Fix the tester's bugs; empty and error states; cost check. **Feature freeze 6 PM** | Retest fixed bugs; run the demo script twice in a row without errors | Record the final video after 6 PM; edit to under 3:00 | Video rough cut done |
| Sun 20, by 8 AM | Final deploy, reseed demo data, README screenshot | Final smoke test on the live URL | Upload video (unlisted), open it signed out, submit the form | **Submitted by 8 AM** |
| Sun 20, 8 AM to midnight | Buffer only: fix only if something is broken | | | Form closes at midnight |

## Agent memory of place names (built 19 Dec)

**What it does:** when a report names a place the agent doesn't know ("Ice near the back gate by the mess"), the review form shows *Crews call this place: back gate by the mess*. The worker picks the location (Mess Ramp) and saves; the agent remembers the name. Next time ("Back gate by the mess is slippery again") it suggests Mess Ramp, says who confirmed it, links the existing issue, and the worker still confirms. Never a silent match.

**Where it is stored:** `backend/src/wsh/memory.py`.
- Amazon Bedrock AgentCore Memory (short-term events, actor `pine-ridge-crew`, session `place-names`) when `AgentMemoryId` is set.
- DynamoDB copy always (`PK=ALIAS#<phrase>`), so nothing is lost and recall falls back to it if AgentCore errors.
- A memory failure never blocks saving a report.

**Status 19 Dec:** AgentCore `CreateMemory` is refused ("Access Denied ... contact customer support") by the same pending account verification as Bedrock, so the live app uses the DynamoDB backend. Once AWS unlocks the account:
1. `python scripts/setup_agent_memory.py` prints the memory id.
2. Deploy with `sam deploy ... --parameter-overrides AgentMemoryId=<id>` (or add it to `deploy_backend.ps1`).
3. `.\scripts\reset_demo.ps1` clears learned names in both places before a video take.

Tests: `backend/tests/test_memory.py` (learning loop, no re-learning official names, double submit, failure isolation, fallback, AgentCore event format with a stub client, DynamoDB via moto).

**Video moment (20 s):** report "Ice near the back gate by the mess" -> pick Mess Ramp -> toast "The agent will now recognise..." -> new report "Back gate by the mess is slippery again" -> "Remembered: crews called ... (confirmed by ...)".

## Launch (deploy) steps

1. Install AWS CLI v2 and AWS SAM CLI; `aws configure` with the team account (budget alarm on first).
2. Bedrock console (us-east-1): enable access to the model in `ModelId` (default `amazon.nova-lite-v1:0`; any Converse-capable model works).
3. Deploy the backend: `.\scripts\deploy_backend.ps1` (builds in %TEMP%, because OneDrive locks the in-folder build directory). **Deployed 18 Dec: ApiUrl https://84vfkh4jib.execute-api.ap-south-1.amazonaws.com**
4. Load or reset demo data: `.\scripts\reset_demo.ps1` (deletes everything in the table and reloads the demo story; asks for confirmation). Run it before every video take.
5. Put the `ApiUrl` in `frontend/config.js`, host `frontend/` (Amplify Hosting manual deploy of a zip, or S3 + CloudFront), then redeploy with `AllowedOrigin` set to that URL.
6. Smoke test on the live URL: handover, report, confirm, resolve, ask.

**Decision, 19 Dec evening:** AWS declined Bedrock access for the new account, so the app presents Google Gemini as its AI. The Bedrock code path stays in place (tried first, fails in under a second) and would take over automatically if AWS approves later.

## Video (under 3:00)

Run `.\scripts\reset_demo.ps1` before every take. Record on a phone (or the browser's phone view).

- **0:00** An icy north entrance at 6 AM. The crew is changing over, and nobody knows it was salted twice. Say "winter" in the first 10 seconds.
- **0:20** Who it's for: campus maintenance crews (also event crews and warehouses).
- **0:35** Report by voice, in Hinglish: "bhai mess ramp pe kaafi fisalan hai, 7 baje namak dala tha par phir jam gaya, namak bhi khatam hone wala hai". Show the draft labelled "AI draft · Google Gemini", with the action, the time, the concern and the status "open". Point out that nothing is saved until the worker checks it. Save.
- **1:05** Memory: report "Ice near the back gate by the mess". The agent doesn't know the place, so the worker teaches it Mess Ramp. Report it again: the agent now remembers the place and says who confirmed it.
- **1:30** Next shift: the handover puts the repeat issue first, with its history and suggested checks. Tap Share and show the WhatsApp-ready text.
- **1:55** Ask "Is the loading area safe for the morning delivery?" The answer comes with the reports it used. Then ask "Who won the cricket match?" The agent says it doesn't know.
- **2:15** AWS: the architecture diagram from the README, Lambda logs and DynamoDB items. Say: "Everything runs on AWS (Amplify, API Gateway, Lambda, DynamoDB, EventBridge), and the agent's AI is Google Gemini, with its key kept encrypted in AWS. If the AI is ever down, a rule-based agent keeps the app working."
- **2:45** Close.

## Writeup checklist

Problem (winter conditions lose context between shifts) · who and why this season · the build · where AWS fits (Amplify, API Gateway, Lambda, DynamoDB, EventBridge, SSM Parameter Store, SAM) and the AI (Google Gemini flash-lite, with a rule-based fallback) · what is real vs demo data · AI tools used: Claude Code (Claude) for building; Google Gemini as the app's runtime AI; plus anything else the team uses.
