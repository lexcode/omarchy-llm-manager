#!/usr/bin/env python3
"""Benchmark catalog models one after the other under the same conditions.

  bench.py [--ctx N] [--mode MODE] [--tools N] MODEL_ID [MODEL_ID...]

Every model gets the same context size, prompts, seed, greedy sampling, reasoning effort and token
limits, on an empty prompt cache. Each is started the way the widget starts it (split, drafter and
llm.env overrides included), so the numbers are for that setup. Prints a Markdown table.

It needs port 8888 and the GPUs to itself: it refuses to run while a server is up, and leaves none.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hw  # noqa: E402
import llmctl  # noqa: E402

URL = f"http://127.0.0.1:{hw.PORT}"
LOG = os.path.join(hw.AI, "bench.log")
CODE = ("Write a Python class LRUCache with get and put in O(1), without OrderedDict. "
        "Then write unit tests for eviction order, overwriting a key and capacity 1.")
# About 3,000 tokens that never change, so prompt speed compares between runs and versions.
LONG = "\n".join(f"def step_{i}(x):\n    return (x * {i * 7919 % 997} + {i * 104729 % 1009}) % {i + 11}" for i in range(110)) \
    + "\n\nWhat does step_42 return for x = 1? Explain briefly."
TOOLS = [{"type": "function", "function": {
    "name": name, "description": text, "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}
    for name, text in (("read_file", "Read a text file."), ("list_dir", "List the files in a directory."))]
SCHEMA = {"type": "object", "properties": {"language": {"type": "string"}, "year": {"type": "integer"}},
          "required": ["language", "year"], "additionalProperties": False}


def chat(messages, max_tokens, **extra):
    """One streamed chat request. Returns the text, tool calls, time to first token and timings."""
    body = {"messages": messages, "max_tokens": max_tokens, "temperature": 0, "seed": 1, "stream": True,
            "reasoning_effort": "low", "cache_prompt": False, **extra}
    req = urllib.request.Request(f"{URL}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    out = {"text": "", "reasoning": "", "calls": {}, "ttft": None, "timings": {}}
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=600) as r:
        for line in r:
            if not line.startswith(b"data: ") or line.strip() == b"data: [DONE]":
                continue
            d = json.loads(line[6:])
            if "error" in d:
                raise RuntimeError(d["error"])
            out["timings"] = d.get("timings") or out["timings"]
            delta = d["choices"][0]["delta"] if d.get("choices") else {}
            text, thought = delta.get("content") or "", delta.get("reasoning_content") or ""
            if out["ttft"] is None and (text or thought or delta.get("tool_calls")):
                out["ttft"] = time.monotonic() - t0
            out["text"] += text
            out["reasoning"] += thought
            for c in delta.get("tool_calls") or []:
                call = out["calls"].setdefault(c["index"], {"id": "", "name": "", "arguments": ""})
                call["id"] = c.get("id") or call["id"]
                call["name"] += c["function"].get("name") or ""
                call["arguments"] += c["function"].get("arguments") or ""
    out["seconds"] = time.monotonic() - t0
    return out


def tool_round(seed):
    """An agent's step: call read_file with the right path, then answer from what it returned."""
    messages = [{"role": "user", "content": "Which port does the app in /srv/app/config.toml listen on? Read the file."}]
    r = chat(messages, 600, tools=TOOLS, seed=seed, temperature=1.0)
    calls = list(r["calls"].values())
    try:
        ok = len(calls) == 1 and calls[0]["name"] == "read_file" \
            and json.loads(calls[0]["arguments"]) == {"path": "/srv/app/config.toml"}
    except ValueError:
        ok = False
    if not ok:
        print(f"  tool round {seed}: called {calls}, said {r['text'][:200]!r}", file=sys.stderr)
        return False
    messages += [{"role": "assistant", "content": r["text"], "tool_calls": [
                    {"id": calls[0]["id"], "type": "function",
                     "function": {"name": "read_file", "arguments": calls[0]["arguments"]}}]},
                 {"role": "tool", "tool_call_id": calls[0]["id"], "content": "[server]\nport = 7412\n"}]
    r = chat(messages, 600, tools=TOOLS, seed=seed, temperature=1.0)
    if "7412" not in r["text"]:
        print(f"  tool round {seed}: answered {r['text'][:200]!r}, called {list(r['calls'].values())}", file=sys.stderr)
        return False
    return True


def schema_ok():
    r = chat([{"role": "user", "content": "Which language did Guido van Rossum create, and in what year was it released?"}],
             600, response_format={"type": "json_schema", "json_schema": {"name": "answer", "schema": SCHEMA}})
    try:
        d = json.loads(r["text"])
        return set(d) == {"language", "year"} and isinstance(d["year"], int)
    except ValueError:
        return False


class Memory(threading.Thread):
    """Samples VRAM per card and the server's RAM until stopped, and keeps the peaks."""
    def __init__(self, pid, gpu_list, before):
        super().__init__(daemon=True)
        self.pid, self.gpus, self.before = pid, gpu_list, before
        self.vram, self.ram, self.halt = {}, 0, threading.Event()

    def run(self):
        while not self.halt.wait(0.5):
            for name, used in vram(self.gpus).items():
                self.vram[name] = max(self.vram.get(name, 0), used - self.before[name])
            try:
                with open(f"/proc/{self.pid}/status") as f:
                    kb = {x.split(":")[0]: x.split()[1] for x in f if x.startswith("Rss")}
                self.ram = max(self.ram, int(kb["RssAnon"]) + int(kb.get("RssShmem", 0)))
            except (OSError, KeyError):
                pass


def vram(gpu_list):
    hw._nvidia_smi.cache_clear()        # it answers once per process otherwise
    return {f"{g['name']} ({g['id']})": g["vramUsedMiB"] or 0 for g in hw.read_live(gpu_list)}


def bench(model_id, mode, ctx, tool_runs):
    os.environ.update(LLM_MODEL=model_id, LLM_CTX=str(ctx))
    argv, info = hw.build_command(mode)
    gpu_list = hw.discrete(hw.gpus())
    before = vram(gpu_list)
    t0 = time.monotonic()
    with open(LOG, "a") as log:
        log.write("+ " + " ".join(argv) + "\n")
        log.flush()
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    memory = Memory(proc.pid, gpu_list, before)
    memory.start()
    try:
        while llmctl.health() != "ready":
            if proc.poll() is not None:
                raise RuntimeError(f"{model_id}: llama-server exited while loading, see {LOG}")
            time.sleep(0.1)
        load = time.monotonic() - t0
        # The first request of each size compiles GPU shaders, so warm up with a long one too.
        chat([{"role": "user", "content": LONG}], 16)
        code = chat([{"role": "user", "content": CODE}], 400)
        long = chat([{"role": "user", "content": LONG}], 64)
        tools = sum(tool_round(seed) for seed in range(tool_runs))
        schema = schema_ok()
    finally:
        memory.halt.set()
        memory.join()
        proc.terminate()
        proc.wait(30)
    draft = code["timings"].get("draft_n")
    row = {"Run on / context": f"{info['mode']} / {info['ctx']}",
           "Load": f"{load:.1f} s",
           "First token, short prompt": f"{code['ttft']:.2f} s",
           "First token, long prompt": f"{long['ttft']:.2f} s ({long['timings']['prompt_n']} tokens)",
           "Prompt speed": f"{long['timings']['prompt_per_second']:.0f} tok/s",
           "Generation speed (coding)": f"{code['timings']['predicted_per_second']:.1f} tok/s",
           "Coding answer, total time": f"{code['seconds']:.1f} s ({code['timings']['predicted_n']} tokens)",
           "Drafted tokens accepted": f"{code['timings']['draft_n_accepted']} of {draft}" if draft else "no drafter"}
    row.update({f"Peak VRAM, {name}": f"{mib / 1024:.1f} GiB" for name, mib in memory.vram.items()})
    row.update({"Peak server RAM, without the mapped model file": f"{memory.ram / 1048576:.1f} GiB",
                "Tool call and answer correct": f"{tools} of {tool_runs}",
                "JSON schema followed": "yes" if schema else "no"})
    return info["modelName"], row


def table(results):
    names, rows = zip(*results)
    out = ["| | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    return "\n".join(out + [f"| {k} | " + " | ".join(r[k] for r in rows) + " |" for k in rows[0]])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("models", nargs="+", metavar="MODEL_ID")
    p.add_argument("--ctx", type=int, default=65536)
    p.add_argument("--mode", default="")
    p.add_argument("--tools", type=int, default=10, help="tool-call rounds per model")
    a = p.parse_args()
    for m in a.models:
        entry = hw.find_model(m)
        if not entry:
            return llmctl.unknown_model(m)
        if not hw.downloaded(entry):
            print(f"{m} isn't downloaded", file=sys.stderr)
            return 1
    if llmctl.find_server()[0]:
        print("A llama-server is running. Stop it first: both models need the memory.", file=sys.stderr)
        return 1
    llmctl.need_server()
    results = []
    for m in a.models:
        print(f"{m}...", file=sys.stderr)
        results.append(bench(m, a.mode or llmctl.read_state()["mode"], a.ctx, a.tools))
    print(table(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
