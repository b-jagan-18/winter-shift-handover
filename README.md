# Winter Shift Handover

Winter Hacks 2026 (WeMakeDevs × AWS Builder Center) · theme: winter and the festive season

**Live demo:** https://main.d1tuesire5nrii.amplifyapp.com (works on any phone, no sign-in)

**Demo video (2:47):** https://youtu.be/_-cTghkBEX0

<img src="docs/img/phone-handover.jpg" alt="The start-of-shift handover on a phone: a summary for the incoming crew, then open issues with the latest action, the remaining concern and suggested checks" width="300" align="right">

Winter problems outlast a shift. A night crew salts an icy entrance and goes home; by morning it is slippery again, and the next crew doesn't know it was ever treated. Geysers fail, pipes freeze, fog rolls into the loading bay, and the details live in someone's head or a WhatsApp scroll.

**Winter Shift Handover** gives a maintenance crew one place to report conditions in plain language, by typing or speaking. It keeps each issue's history across shifts, and hands the next crew a prioritised handover. An AI agent remembers what happened, what was tried and what still needs attention.

- **Report** by voice or text, in English or Hinglish ("namak dala 7 baje, abhi bhi slippery"). The agent drafts a structured record: place, condition, action, time, concern and status.
- **Review**: the worker confirms or corrects every field, and nothing is saved before that. If a place name is unclear, the agent offers choices instead of guessing.
- **Same problem or a new one?** The agent scores each open issue at that place for similarity (same specific condition, shared wording, "again"/"still"), and the AI compares the descriptions on close calls. It then suggests "same problem" (70% or more), "might be the same" (45–70%) or "a different problem", with the reason, for example "this report is about tripping; that issue is about no hot water". The worker decides.
- **Hand over**: open issues come first, and repeat problems rank higher. The handover also shows what changed this shift, earlier history and suggested checks ("treated before but slippery again: consider sand or a sign").
- **Share**: one tap sends the handover to the crew's group chat.
- **Remember**: when a crew calls a place by a name the agent doesn't know ("the back gate by the mess"), the agent learns it once a worker confirms the location, and suggests it next time.
- **Ask**: "What's still open near the loading area?" Answers come only from saved reports, which are shown alongside. If nothing was reported about a place or problem, it says so as good news ("no issues have been reported at Mess Ramp, so nothing needs attention there on record"); for questions unrelated to the site, it says it doesn't know instead of guessing.

All data is fictional (Pine Ridge Campus). The app knows only what workers report; it does not monitor anything live.

<br clear="right">

## How it works

```mermaid
flowchart LR
    W["Crew phone<br/>(voice or text)"] --> A["AWS Amplify<br/>web app"]
    A --> G["API Gateway<br/>HTTP API (throttled)"]
    G --> L["AWS Lambda<br/>Python agent"]
    L --> D[("Amazon DynamoDB<br/>issues, timeline,<br/>learned place names")]
    L --> K["AWS SSM<br/>Parameter Store<br/>(encrypted AI key)"]
    L --> AI["Google Gemini<br/>(flash-lite models)"]
    E["EventBridge<br/>every 5 min"] -. keep warm .-> L
```

| AWS service | What it does here |
|---|---|
| **AWS Lambda** | One Python function: the agent, its routes and the business rules. It calls the AI and checks every answer against the saved reports |
| **Amazon DynamoDB** | Single-table store for issues, their timelines, idempotency keys and the place names crews teach the agent; versioned writes so two workers can't overwrite each other |
| **AWS SSM Parameter Store** | Keeps the AI's API key encrypted, out of the code |
| **Amazon API Gateway** | HTTP API with rate limits that protect the demo |
| **AWS Amplify Hosting** | Serves the phone-first web app |
| **Amazon EventBridge** | Keeps the function warm so the first person to open the app doesn't wait |
| **AWS SAM** | The whole backend is one template: [infra/template.yaml](infra/template.yaml) |

The AI is **Google Gemini** (flash-lite models). It turns a messy report into a draft record, writes the handover summary, and answers questions from the saved reports only.

### Built to be trusted on a cold morning

- **A human confirms every record.** The AI drafts and a worker saves. Text in a report that tries to give the agent orders is ignored.
- **The agent never guesses.** Answers cite the saved reports they came from, and remembered place names are only ever suggestions.
- **It keeps working when the AI doesn't.** The agent tries five Gemini models in turn; a model that hits its limit rests while the others answer, and repeat requests reuse the AI's earlier answer for 10 minutes. If none answers within seconds, a rule-based agent takes over. The page always shows which one answered: "AI draft · Google Gemini" or "Draft by rules". The rule-based agent understands Hinglish, several actions in one report, and vague times, and it passes the same 18-case eval as Gemini ([backend/eval](backend/eval/bedrock_eval.py)).
- **Safe on a bad network.** Pressing Save twice, or retrying after a dropped connection, never creates duplicates. When a reply never arrives, the app keeps the report on screen and says so.
- **Fast on a phone.** The issue cards appear in about 0.2 s and the AI summary fills in after (it used to wait about 3 s for the AI). A handover reads the database 4 times instead of 9, and resolved issues that haven't changed aren't read at all. Every request logs its database and AI time (without logging any report text), and returns it in a `Server-Timing` header.
- **Locked to its own website.** The API answers browser calls only from the app's own site, and it is rate-limited. There's no sign-in yet (fine for fictional demo data); a real deployment would add crew sign-in, for example with Amazon Cognito.
- **Safe with several workers at once.** Conditional writes plus automatic retry mean six people updating the same issue at once all get saved, in order.

## Run locally (no AWS needed)

```powershell
python scripts/local_server.py
```

Open http://localhost:8000. It uses an in-memory store, the demo scenario and the rule-based agent.
To use the AI locally (needs `aws login`; the key is read from AWS): `$env:LLM_PROVIDER="bedrock"; $env:BACKUP_AI_KEY_PARAM="/winter-shift-handover/backup-ai-key"; python scripts/local_server.py`.

## Tests

```powershell
python -m venv .venv; .venv\Scripts\pip install -r requirements-dev.txt
cd backend; ..\.venv\Scripts\python -m pytest -q
```

244 tests cover:
- extraction, including Hinglish and injection attempts;
- grounding and place matching;
- the place-name memory;
- concurrent updates and idempotency;
- DynamoDB, using moto;
- API errors and the fall-back from the AI to the rules;
- duplicate detection that reads negation ("no ice on the steps", "fog has cleared", "barf nahi hai");
- the page logic for Share and the "Add to" choice (`frontend/tests`, run with Node's built-in test runner when Node is installed).

A stress test of 30 messy reports and 32 questions (Hinglish, typos, dates, off-topic) also passes in full. Separately, the 18-case agent eval runs from `backend/src` with `python ../eval/bedrock_eval.py` (the AI) or `--rules` (the fallback). Gemini scores 18/18; so do the rules.

## Deploy

- Backend: `.\scripts\deploy_backend.ps1` (SAM).
- Web app: `.\scripts\deploy_frontend.ps1` (Amplify).
- Reset the demo data: `.\scripts\reset_demo.ps1`.

Details are in [docs/PLAN.md](docs/PLAN.md). For a plain-words tour of every file, see [docs/GUIDE.md](docs/GUIDE.md).

## AI tools used

**Used to build the project:**
- **Claude Code (Anthropic)** helped write the code, tests and docs.

**Used inside the app (runtime AI):**
- **Google Gemini** (`gemini-3.5-flash-lite`, with `gemini-3.1-flash-lite-preview` and `gemini-flash-lite-latest` as backups) drafts records, writes handover summaries and answers questions. It's called from the app's AWS Lambda function, and its API key is stored encrypted in AWS SSM Parameter Store.
- A **rule-based agent** (no AI model) takes over if Gemini is unavailable, so the app always works. The page always shows which one answered.


## Licence

MIT
