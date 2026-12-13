"""A hand-written agent loop: model -> tool calls -> results -> model."""
import datetime
import sys
import zoneinfo

import anthropic

from tools import TOOLS, run_tool

MODEL = "qwen3-cpu"
MAX_ROUNDS = 6


def system_prompt() -> str:
    now = datetime.datetime.now(zoneinfo.ZoneInfo("Europe/Stockholm"))
    return (
        "You answer questions about public transport in Sweden using the tools. "
        f"It is now {now:%A %Y-%m-%d %H:%M} in Sweden. "
        "Get stop ids from find_stop and never invent them. "
        "Only state times, lines and platforms that a tool returned. "
        "Keep the answer short."
    )


def ask(question: str) -> None:
    # A local server ignores the key, but the SDK requires one.
    client = anthropic.Anthropic(base_url="http://localhost:11434", api_key="ollama",
                                 timeout=1200, max_retries=0)
    system = system_prompt()
    messages = [{"role": "user", "content": question}]

    for round_number in range(1, MAX_ROUNDS + 1):
        print(f"\n--- round {round_number}: waiting for the model...", flush=True)
        try:
            response = client.messages.create(
                model=MODEL, max_tokens=2000, system=system, tools=TOOLS, messages=messages)
        except anthropic.APITimeoutError:  # a subclass of APIConnectionError, so it goes first
            sys.exit("The model took too long to answer.")
        except anthropic.APIConnectionError:
            sys.exit("Could not connect to the model server. Is Ollama running?")
        print(f"stop_reason={response.stop_reason} "
              f"tokens in={response.usage.input_tokens} out={response.usage.output_tokens}")
        # The model keeps no memory, so every turn goes back into the history.
        messages.append({"role": "assistant", "content": response.content})

        results = []
        for block in response.content:
            if block.type == "text" and block.text.strip():
                print(block.text.strip())
            elif block.type == "tool_use":
                print(f"tool call: {block.name}({block.input})")
                content, is_error = run_tool(block.name, block.input)
                print(f"   -> {content[:200]}")
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": content, "is_error": is_error})

        if response.stop_reason == "max_tokens":
            print("\nStopped: the reply hit max_tokens.")
            return
        if not results:
            return
        # All results for one turn go back together, in a single user message.
        messages.append({"role": "user", "content": results})

    print(f"\nStopped after {MAX_ROUNDS} rounds without a final answer.")


if __name__ == "__main__":
    ask(" ".join(sys.argv[1:]) or "How do I get from Helsingborg to Malmö now?")
