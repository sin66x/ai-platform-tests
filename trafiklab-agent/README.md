# Trafiklab agent

A small agent that answers questions about Swedish public transport, using a local
model and hand-written tools. Built to learn how tool use works.
Notes written 2026-12-13.

## How it fits together

```
you ── question ──> agent.py ── messages + TOOLS ──> Ollama (qwen3-cpu)
                       ^                                   |
                       |            "call find_stop(...)"  |
                       |<──────────────────────────────────┘
                       |
                    tools.py (run_tool) ──> trafiklab.py ──> Trafiklab APIs
                       |
                       └── tool_result ──> back to the model, until it answers in text
```

The model never calls an API. It only asks for a call; our code runs it.

| File | Job |
|---|---|
| `trafiklab.py` | Talks to Trafiklab and returns small, clean results |
| `tools.py` | Describes the functions to the model and runs what it asks for |
| `agent.py` | The loop between the model and the tools |
| `Modelfile` | Settings for the `qwen3-cpu` model |

## Setup

### 1. Install Ollama

- Downloads: https://ollama.com/download
- Linux guide: https://docs.ollama.com/linux

On Linux:

```sh
curl -fsSL https://ollama.com/install.sh | sh
ollama --version
```

### 2. Get the API keys

Both are free to create. Each API needs its own key.

1. Register at https://developer.trafiklab.se/register and verify your email
   (signing up with GitHub also works).
2. Open your project list and click **New project**.
3. In the project, pick **Trafiklab Realtime APIs** in the dropdown and click
   **Add API key to project**.
4. Do the same for **ResRobot v2.1**.

| API | Used for | Environment variable | Docs |
|---|---|---|---|
| Trafiklab Realtime | stops, departures, arrivals | `TRAFIKLAB_KEY` | https://www.trafiklab.se/api/our-apis/trafiklab-realtime-apis/ |
| ResRobot v2.1 | trip planning | `RESROBOT_KEY` | https://trafiklab.se/api/our-apis/resrobot-v21/route-planner |

Keys start at a low quota level, enough for testing. Higher levels can be requested in
the portal. Guide: https://www.trafiklab.se/docs/getting-started/using-trafiklab/

Set the keys in the shell you run the code from. This asks for them without showing them:

```zsh
read -s "TRAFIKLAB_KEY?Trafiklab key: "; echo
read -s "RESROBOT_KEY?ResRobot key: "; echo
export TRAFIKLAB_KEY RESROBOT_KEY
```

In bash, use `read -rsp "Trafiklab key: " TRAFIKLAB_KEY` instead. Never commit a key.

### 3. Run the agent

```sh
cd trafiklab-agent
python3 -m venv .venv                      # first time only
.venv/bin/pip install anthropic            # first time only
ollama pull qwen3:4b-instruct              # first time only
ollama create qwen3-cpu -f Modelfile       # first time only
.venv/bin/python agent.py "How do I get from Helsingborg to Malmö now?"
```

The client also works without any model:

```sh
python3 trafiklab.py Uppsala TRAIN               # stops, departures, arrivals, cancellations
python3 trafiklab.py trip Helsingborg Malmö      # journeys
python3 trafiklab.py trip Helsingborg Uppsala 17:00
```

## Ollama commands we used

| Command | What it does |
|---|---|
| `ollama pull <model>` | Download a model |
| `ollama run <model>` | Chat in the terminal |
| `ollama run <model> --hidethinking` | Hide a thinking model's reasoning (it still runs) |
| `ollama list` | Show downloaded models |
| `ollama ps` | Show loaded models, CPU/GPU split and context size |
| `ollama stop <model>` | Unload a model from memory |
| `ollama rm <model>` | Delete a model |
| `ollama create <name> -f Modelfile` | Make a model with your own settings |
| `ollama signin` | Sign in for cloud models |

At the `>>>` prompt, `/set parameter num_gpu 0` runs the current chat on the CPU.

Calling the API directly:

```sh
curl http://localhost:11434/api/chat -d '{
  "model": "qwen3:4b-instruct",
  "messages": [{"role": "user", "content": "Say hi in five words"}],
  "stream": false
}'
```

Service and logs (Linux):

```sh
systemctl status ollama
journalctl -u ollama --since "-10min"
```

Storing models on another disk. The `ollama` user must be able to reach the folder:

```sh
sudo mkdir -p /path/to/models
sudo chown -R ollama:ollama /path/to/models
sudo systemctl edit ollama        # add the two lines below
#   [Service]
#   Environment="OLLAMA_MODELS=/path/to/models"
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

References: [FAQ](https://docs.ollama.com/faq),
[Modelfile](https://docs.ollama.com/modelfile),
[Anthropic-compatible API](https://docs.ollama.com/api/anthropic-compatibility)

## `trafiklab.py`: the client

| Function | Returns |
|---|---|
| `find_stop(name, limit=5)` | stop id, name, transport modes |
| `get_departures(stop_id, transport_mode, limit, canceled_only)` | time, delay, line, destination, platform, canceled, alerts |
| `get_arrivals(...)` | the same, with origin instead of destination |
| `plan_trip(origin_id, destination_id, time, date, limit)` | journeys with duration, changes and legs |

Design choices:

- **Trim the response.** Only the fields needed to answer are returned.
- **Filter before limiting**, so a cancellation late in the hour is not cut off.
- **Treat arguments as untrusted.** The model chooses them. Stop ids must be digits,
  modes come from a fixed list, limits are capped.
- **Safe error messages.** Errors never contain the URL or key, and say what to fix.

## `tools.py`: what the model sees

Each tool has a `name`, a `description` and an `input_schema` (JSON Schema).
The model knows nothing else about the code, so descriptions say when to use a tool
and in what order (`find_stop` first).

`run_tool(name, arguments)` returns `(text, is_error)`. A bad call becomes an error
result that the model can read and correct, instead of a crash.

- **Arguments are checked against the tool's schema first.** Small models send wrong
  types, and in Python the string `"false"` is truthy. Harmless slips are converted.
- **An unexpected API response** becomes a short error for the model, and the
  traceback is logged for the developer.
- **Other exceptions are not caught.** They are bugs in the code, and reporting them
  as bad arguments would only make the model retry.

## `agent.py`: the loop

1. Send the system prompt, the tools and the message history.
2. Append the model's reply to the history. The model has no memory between calls.
3. For each `tool_use` block, run the tool and make a `tool_result` with the same `tool_use_id`.
4. Send all results back in one `user` message and repeat.
5. Stop when there is no tool call, on `max_tokens`, or after 6 rounds.

The system prompt includes the current date and time in Sweden, and tells the model
not to invent ids, times or platforms. A prompt is a request, not a guarantee, so
check answers against the tool results.

The `anthropic` SDK talks to Ollama's Anthropic-compatible endpoint (`/v1/messages`)
through `base_url="http://localhost:11434"`. For real Claude, remove `base_url`, use a
real API key and change the model name (paid). Ollama supports only part of the API.

## `Modelfile`: why `qwen3-cpu` exists

```
FROM qwen3:4b-instruct
PARAMETER num_gpu 0
PARAMETER num_ctx 8192
```

`num_gpu 0` runs the model on the CPU, which was faster than the GPU in our tests.
The Anthropic-style endpoint has no field for `num_gpu` or `num_ctx`, so the settings
are attached to a named model. It shares the weights of `qwen3:4b-instruct`. The first
version used the thinking model `qwen3:4b`, which spent all 2,000 output tokens on
round 1 without calling a tool.

## What we learned

### Running models locally
- **Model size matters most.** A model too large for memory is far too slow to use.
- **A GPU is not automatically faster.** It depends on the card and its driver, so
  measure tokens per second both ways.
- **Thinking models are slow for simple things.** `qwen3:4b` wrote hundreds of tokens
  of reasoning to say "hi". `think: false` and `/no_think` did not stop it.
  The non-thinking `qwen3:4b-instruct` fixed this for the agent.
- **Formats:** GGUF models run widely. MLX models need Apple Silicon.
- **Cloud models** run remotely but may cost money: `deepseek-v4.1-flash:cloud`
  answered `402 Payment Required`.

### Tokens and context
- The context window holds everything: system prompt, tools, question, tool calls,
  results, thinking and answer.
- One raw departures response was about 48,000 characters, roughly **20,000 tokens**
  (measured at 2.4 characters per token; JSON is dense). The window was 4,096.
- Five trimmed departures were **268 tokens**.
- **A tool should return what the model needs, not what the API sends.**

### Working with real APIs
- Error messages can leak secrets: Trafiklab echoed an invalid key back in its error.
- Departure boards cover only the next 60 minutes.
- Trains we checked had no platform. Say "unknown" rather than guess.
- Trip results showed timetable times; we saw no live delay data in them.

## Known gaps and ideas

- **No "arrive by" search.** `plan_trip` treats `time` as the departure time, so
  "I need to be there at 13:00" can give a wrong answer. ResRobot has an arrival-search
  option; adding it as `arrive_by` is the obvious next change.
- Cancellation handling was tested with made-up data only.
- No streaming, so nothing shows while the model is working.
- No automated tests or evals. A good next step: a few fixed questions, checking which
  tools were called and whether the answer matches the tool results.

## First end-to-end run

Question: "How do I get from Helsingborg to Malmö now?" with `qwen3-cpu`
(based on `qwen3:4b-instruct`).

| Round | Model did | Output tokens |
|---|---|---|
| 1 | Called `find_stop` for both places in one turn | 43 |
| 2 | Called `plan_trip` with the ids, date and time | 69 |
| 3 | Answered in text | 149 |

- It took 2 minutes 17 seconds, on CPU.
- The three journeys in the answer matched the `plan_trip` data: lines, times and changes.
- It listed them by departure and did not point out that the second one arrives first.
- The printed `tokens in` went down after round 1. It likely counts only tokens that
  were not cached, so it does not show how full the context window is.
