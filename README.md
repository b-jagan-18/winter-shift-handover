# Winter Shift Handover

Winter Hacks 2026 (WeMakeDevs × AWS Builder Center) · theme: winter and the festive season

**Live demo:** https://main.d1tuesire5nrii.amplifyapp.com (works on any phone, no sign-in)

<img src="docs/img/phone-handover.jpg" alt="The start-of-shift handover on a phone: a summary for the incoming crew, then open issues with the latest action, the remaining concern and suggested checks" width="300" align="right">

Winter problems outlast a shift. A night crew salts an icy entrance and goes home; by morning it is slippery again, and the next crew doesn't know it was ever treated. Geysers fail, pipes freeze, fog rolls into the loading bay, and the details live in someone's head or a WhatsApp scroll.

**Winter Shift Handover** gives a maintenance crew one place to report conditions in plain language, by typing or speaking. It keeps each issue's history across shifts, and hands the next crew a prioritised handover. An AI agent remembers what happened, what was tried and what still needs attention.

- **Report** by voice or text, in English or Hinglish ("namak dala 7 baje, abhi bhi slippery"). The agent drafts a structured record: place, condition, action, time, concern and status.
- **Review**: the worker confirms or corrects every field, and nothing is saved before that. If a place name is unclear, the agent offers choices instead of guessing.
- **Hand over**: open issues come first, and repeat problems rank higher. The handover also shows what changed this shift, earlier history and suggested checks ("treated before but slippery again: consider sand or a sign").
- **Share**: one tap sends the handover to the crew's group chat.
- **Remember**: when a crew calls a place by a name the agent doesn't know ("the back gate by the mess"), the agent learns it once a worker confirms the location, and suggests it next time.
- **Ask**: "What's still open near the loading area?" Answers come only from saved reports, which are shown alongside. If no report covers the question, the agent says it doesn't know instead of guessing.

All data is fictional (Pine Ridge Campus). The app knows only what workers report; it does not monitor anything live.

<br clear="right">

## How it works

```mermaid
flowchart LR
    W["Crew phone<br/>(voice or text)"] --> A["AWS Amplify<br/>web app"]
    A --> G["API Gateway<br/>HTTP API (throttled)"]
    G --> L["AWS Lambda<br/>Python agent"]
    L --> D[("Amazon DynamoDB<br/>issues, timeline,<br/>learned place names")]
    L --> B["Amazon Bedrock<br/>Nova Lite (Converse)"]
    L --> M["Bedrock AgentCore<br/>Memory"]
    E["EventBridge<br/>every 5 min"] -. keep warm .-> L
```

| AWS service | What it does here |
|---|---|
| **Amazon Bedrock** (Nova Lite via the APAC inference profile) | Turns a messy report into a draft record, writes the handover summary, and answers questions from the saved reports only |
| **Bedrock AgentCore Memory** | Long-term memory of the place names crews actually use |
| **AWS Lambda** | One Python function: the agent, its routes and the business rules |
| **Amazon DynamoDB** | Single-table store for issues, their timelines and idempotency keys; versioned writes so two workers can't overwrite each other |
| **Amazon API Gateway** | HTTP API with rate limits that protect the demo |
| **AWS Amplify Hosting** | Serves the phone-first web app |
| **Amazon EventBridge** | Keeps the function warm so the first person to open the app doesn't wait |
| **AWS SAM** | The whole backend is one template: [infra/template.yaml](infra/template.yaml) |

### Built to be trusted on a cold morning

- **A human confirms every record.** The AI drafts and a worker saves. Text in a report that tries to give the agent orders is ignored.
- **The agent never guesses.** Answers cite the saved reports they came from, and remembered place names are only ever suggestions.
- **It keeps working when the AI doesn't.** If Bedrock is slow or unavailable, a backup model (Google Gemini) takes over. If that fails too, a rule-based agent takes over within seconds. The page always shows which one answered: "AI draft · Amazon Bedrock", "AI draft · Google Gemini" or "Draft by rules". The rule-based agent understands Hinglish, several actions in one report, and vague times, and it passes the same 15-case eval ([backend/eval](backend/eval/bedrock_eval.py)).
- **Safe on a bad network.** Pressing Save twice, or retrying after a dropped connection, never creates duplicates. When a reply never arrives, the app keeps the report on screen and says so.
- **Safe with several workers at once.** Conditional writes plus automatic retry mean six people updating the same issue at once all get saved, in order.

> **Status, 19 Dec:** our new AWS account is waiting for AWS to approve Bedrock and AgentCore (support case open). Until then the live demo uses the backup model (Google Gemini, called from the same Lambda, with its key encrypted in AWS SSM Parameter Store) or the rule-based agent, and keeps learned place names in DynamoDB. Both switch to Bedrock and AgentCore automatically once AWS approves the account, with no code change.

## Run locally (no AWS needed)

```powershell
python scripts/local_server.py
```

Open http://localhost:8000. It uses an in-memory store, the demo scenario and the rule-based agent.
To use Bedrock locally: `$env:LLM_PROVIDER="bedrock"; python scripts/local_server.py` (needs AWS credentials and model access).

## Tests

```powershell
python -m venv .venv; .venv\Scripts\pip install -r requirements-dev.txt
cd backend; ..\.venv\Scripts\python -m pytest -q
```

139 tests cover:
- extraction, including Hinglish and injection attempts;
- grounding and place matching;
- the place-name memory;
- concurrent updates and idempotency;
- DynamoDB, using moto;
- API errors and the Bedrock fallback.

Separately, the 15-case agent eval runs from `backend/src` with `python ../eval/bedrock_eval.py` (Bedrock, then the Gemini backup) or `--rules` (the fallback). Gemini scores 15/15; so do the rules.

## Deploy

- Backend: `.\scripts\deploy_backend.ps1` (SAM).
- Web app: `.\scripts\deploy_frontend.ps1` (Amplify).
- Reset the demo data: `.\scripts\reset_demo.ps1`.

Details are in [docs/PLAN.md](docs/PLAN.md). For a plain-words tour of every file, see [docs/GUIDE.md](docs/GUIDE.md).

## AI tools used

**Used to build the project:**
- **Claude Code (Anthropic)** helped write the code, tests and docs.

**Used inside the app (runtime AI):**
- **Amazon Bedrock (Amazon Nova Lite)** is the agent's first choice for drafting records, writing handover summaries and answering questions. It's built in and tested, and waiting on AWS approval for our new account.
- **Google Gemini** (`gemini-3.5-flash-lite`, with `gemini-3.1-flash-lite-preview` and `gemini-flash-lite-latest` as backups) answers while Bedrock is unavailable. It's called from the same AWS Lambda function, and its API key is stored encrypted in AWS SSM Parameter Store.
- A **rule-based agent** (no AI model) takes over if both are unavailable, so the app always works. The page always shows which one answered.

The team will add any other tools used for the video or writeup before submitting.

## Licence

MIT
