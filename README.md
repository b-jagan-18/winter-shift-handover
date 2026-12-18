# Winter Shift Handover

Winter Hacks 2026 (WeMakeDevs × AWS Builder Center) · theme: winter and the festive season

Winter conditions span shifts. A night crew salts an icy entrance and goes home; by morning it is slippery again, and the next crew doesn't know it was ever treated. **Winter Shift Handover** gives a maintenance team one place to report conditions in plain language, keeps each issue's history across shifts, and hands the next crew a prioritised handover, with an AI agent that remembers what happened, what was tried, and what still needs attention.

- **Report** in plain text; the agent drafts a structured record (place, condition, action, time, concern, status).
- **Review**: the worker confirms or corrects; nothing is saved before that. Uncertain place names are offered as choices, never merged silently.
- **Hand over**: open issues first (repeat problems boosted), recent changes, earlier history, suggested checks.
- **Remember**: when a crew uses a place name the agent doesn't know, it learns it after the worker confirms the location, and suggests it next time (Amazon Bedrock AgentCore Memory, with a DynamoDB copy).
- **Ask**: "What's still open near the loading bay?" Answers come only from saved reports, with the reports shown. No record means "I don't know".

**Live demo:** https://main.d1tuesire5nrii.amplifyapp.com

All data is fictional (Pine Ridge Campus). The app knows only what workers report; it does not monitor anything live.

## Run locally (no AWS needed)

```powershell
python scripts/local_server.py
```

Open http://localhost:8000. It uses an in-memory store, the demo scenario and the rule-based agent.
To use Bedrock locally: `$env:LLM_PROVIDER="bedrock"; python scripts/local_server.py` (needs AWS credentials and model access).

## Tests

```powershell
python -m venv .venv; .venv\Scripts\pip install boto3 moto pytest
cd backend; ..\.venv\Scripts\python -m pytest -q
```

## AWS

Amplify Hosting (web page) → API Gateway (HTTP API) → Lambda (Python) → DynamoDB, with Amazon Bedrock (Converse API) for drafting, handover summaries and answers. Deploy the backend with SAM (see [docs/PLAN.md](docs/PLAN.md#launch-deploy-steps)); redeploy the web page with `.\scripts\deploy_frontend.ps1`.

## AI tools used

Claude Code (Anthropic) helped write code and docs. The team will list any other tools here before submitting.

## Licence

MIT
