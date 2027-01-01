# Local Ollama model

AgentKernel can use a local Ollama provider in the same ordered provider list as
OpenAI and Anthropic. It sends only the prompt to the configured local endpoint,
uses a 120-second response timeout, records prompt/completion token counts, and
records zero API cost. The provider's response is untrusted model output. It
cannot authorize refunds, bypass policy, or replace a required human approval.

Defaults are `OLLAMA_BASE_URL=http://127.0.0.1:11434` for host execution and
`OLLAMA_BASE_URL=http://host.docker.internal:11434` in Compose, with
`OLLAMA_MODEL=qwen3:4b-instruct`. Override these in the local ignored `.env` if
the local Ollama server uses another host or model. Ollama must be reachable
from the worker container for real workflow runs; the host test alone does not
prove that network path.

## Local verification

```text
ollama list
python -c "from agentkernel.models import generate; r,a=generate('Reply with exactly: local model ready',['ollama']); print(f'MODEL={r.model} OUTPUT={r.text.strip()} TOKENS={r.input_tokens}+{r.output_tokens} COST_MICROUSD={r.cost_microusd} ATTEMPTED={a}')"
MODEL=qwen3:4b-instruct OUTPUT=local model ready TOKENS=15+4 COST_MICROUSD=0 ATTEMPTED=['ollama']
docker compose exec -T worker python -c "from agentkernel.models import generate; r,a=generate('Reply with exactly: container model ready',['ollama']); print(f'MODEL={r.model} OUTPUT={r.text.strip()} TOKENS={r.input_tokens}+{r.output_tokens} COST_MICROUSD={r.cost_microusd} ATTEMPTED={a}')"
MODEL=qwen3:4b-instruct OUTPUT=container model ready TOKENS=15+4 COST_MICROUSD=0 ATTEMPTED=['ollama']
```

The local Ollama endpoint, AgentKernel provider adapter, and Compose worker's
route to the host Ollama service were exercised with synthetic prompts. Unit
tests use an HTTP mock to verify token accounting and provider fallback without
making a paid call. Ollama runs locally and does not require an API key or paid
account.
