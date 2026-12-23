"""CPU-only output-projection LoRA trainer & Modelfile builder for Qwen2.5 7B production styles."""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import requests


def _ensure_gguf_importable() -> None:
    try:
        import gguf  # noqa: F401
        return
    except ImportError:
        lab_lora = Path(__file__).resolve().parent.parent.parent / "auto-vid-gen-lab" / ".runtime" / "lora"
        if lab_lora.is_dir() and str(lab_lora) not in sys.path:
            sys.path.insert(0, str(lab_lora))


def local_weights() -> Path:
    root = Path(os.environ.get("OLLAMA_MODELS", Path.home() / ".ollama/models"))
    manifest = root / "manifests/registry.ollama.ai/library/qwen2.5/7b"
    layers = json.loads(manifest.read_text(encoding="utf-8"))["layers"]
    model = next(layer for layer in layers if layer["mediaType"] == "application/vnd.ollama.image.model")
    return root / "blobs" / model["digest"].replace(":", "-")


@contextmanager
def local_server(exe: Path, model: Path, log: Path, threads: int, *flags: str):
    """Run an isolated temporary llama-server process without touching Ollama port 11434."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    args = [str(exe), "--model", str(model), "--host", "127.0.0.1", "--port", str(port),
            "--offline", "--no-webui", "-t", str(threads), "-np", "1", "-c", "512",
            "-b", "256", "-ub", "256", "--no-warmup", "--load-mode", "mmap", *flags]
    with log.open("w", encoding="utf-8") as output, requests.Session() as session:
        session.trust_env = False
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        proc = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT, creationflags=creation_flags)
        try:
            if os.name == "nt":
                from training.windows_budget import limit_resident_memory
                limit_resident_memory(proc.pid)
            deadline = time.monotonic() + 180
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    if session.get(url + "/health", timeout=2).ok:
                        break
                except requests.RequestException:
                    pass
                time.sleep(0.5)
            else:
                raise RuntimeError(f"Unable to load Qwen2.5 7B server. See {log}")

            def post(endpoint, **payload):
                response = session.post(url + endpoint, json=payload, timeout=150)
                response.raise_for_status()
                return response.json()

            yield post
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=20)


def prompt(fact: str) -> str:
    return ("<|im_start|>user\nWrite a vivid, naturally paced two-sentence spoken opening with clear camera imagery. "
            "No preamble.\n" + fact + "<|im_end|>\n<|im_start|>assistant\n")


def features(post, rows):
    states, targets, splits = [], [], []
    for idx, row in enumerate(rows, 1):
        prefix = post("/tokenize", content=prompt(row["fact"]), add_special=False, parse_special=True)["tokens"]
        answer = post("/tokenize", content=row["opening"] + "<|im_end|>", add_special=False,
                      parse_special=True)["tokens"]
        tokens = prefix + answer[:-1]
        if not prefix or not answer or len(tokens) > 256:
            raise ValueError(f"Invalid example {idx}")
        result = post("/embeddings", input=tokens)
        hidden = np.asarray(result[0]["embedding"], dtype=np.float32)
        if hidden.shape != (len(tokens), 3584) or not np.isfinite(hidden).all():
            raise ValueError(f"Unexpected Qwen2.5 7B features {hidden.shape}")
        states.append(hidden[len(prefix) - 1:])
        targets.extend(answer)
        splits.extend([row["split"]] * len(answer))
        print(f"Cached studio example {idx}/{len(rows)}", flush=True)
    return np.concatenate(states), np.array(targets), np.array(splits)


def frozen_logits(model, hidden):
    _ensure_gguf_importable()
    import gguf
    reader = gguf.GGUFReader(model)
    if reader.fields["general.architecture"].contents() != "qwen2":
        raise ValueError("Requires Qwen2.5 7B GGUF")
    output = next(t for t in reader.tensors if t.name == "output.weight")
    logits = np.empty((len(hidden), len(output.data)), dtype=np.float32)
    for start in range(0, len(output.data), 1024):
        block = gguf.dequantize(output.data[start:start + 1024], output.tensor_type)
        logits[:, start:start + len(block)] = hidden @ block.T
    return logits


def export(path, a, b):
    _ensure_gguf_importable()
    import gguf
    writer = gguf.GGUFWriter(path, "qwen2")
    writer.add_type("adapter")
    writer.add_string(gguf.Keys.Adapter.TYPE, "lora")
    writer.add_float32(gguf.Keys.Adapter.LORA_ALPHA, float(len(a)))
    writer.add_tensor("output.weight.lora_a", a)
    writer.add_tensor("output.weight.lora_b", b)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()


def fit(hidden, labels, splits, logits, threads, out):
    import torch
    from torch.nn.functional import cross_entropy
    torch.set_num_threads(threads)
    x, y, base = map(torch.from_numpy, (hidden, labels, logits))
    train, dev, test = [torch.from_numpy(np.flatnonzero(splits == name))
                        for name in ("train", "dev", "test")]
    if not all(len(s) for s in (train, dev, test)):
        raise ValueError("Provide separate train, dev and test examples")

    @torch.no_grad()
    def loss(indices, adapter=None):
        z = base[indices]
        if adapter is not None:
            a, b = adapter
            z = z + (x[indices] @ a.T) @ b.T
        return cross_entropy(z, y[indices]).item()

    report = {"token_counts": list(map(len, (train, dev, test))),
              "base_dev_nll": loss(dev), "trials": []}
    if not 0 < report["base_dev_nll"] < 10:
        raise ValueError("Unexpected base loss. Verify hidden states and token alignment.")
    best = None
    for rank, lr in ((4, 0.0004), (8, 0.0008), (16, 0.0004)):
        torch.manual_seed(42)
        a = torch.nn.Parameter(torch.empty(rank, x.shape[1]))
        torch.nn.init.kaiming_uniform_(a, a=5 ** 0.5)
        b = torch.nn.Parameter(torch.zeros(base.shape[1], rank))
        optimizer = torch.optim.AdamW([a, b], lr=lr)
        for epoch in range(1, 5):
            for ix in train[torch.randperm(len(train))].split(32):
                optimizer.zero_grad(set_to_none=True)
                prediction = base[ix] + (x[ix] @ a.T) @ b.T
                objective = cross_entropy(prediction, y[ix])
                objective.backward()
                torch.nn.utils.clip_grad_norm_([a, b], 1.0)
                optimizer.step()
            score = loss(dev, (a, b))
            trial = dict(rank=rank, lr=lr, epoch=epoch, dev_nll=score)
            print(trial, flush=True)
            report["trials"].append(trial)
            if np.isfinite(score) and (best is None or score < best[0]["dev_nll"]):
                best = (trial, a.detach().clone(), b.detach().clone())
    if best is None:
        raise RuntimeError("No finite validation result")
    selected, a, b = best
    report.update(selected=selected, base_test_nll=loss(test), adapter_test_nll=loss(test, (a, b)))
    export(out / "studio_style.gguf", a.numpy(), b.numpy())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(os.getenv("LOCALAPPDATA", ".")) /
                        "Programs/Ollama/lib/ollama/llama-server.exe")
    parser.add_argument("--data", type=Path, default=Path(__file__).with_name("studio_curriculum.jsonl"))
    parser.add_argument("--out", type=Path, default=Path("data/lora-7b"))
    parser.add_argument("--threads", type=int, default=6)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    model = local_weights()
    rows = [json.loads(line) for line in args.data.read_text(encoding="utf-8").splitlines() if line.strip()]
    with local_server(args.server, model, args.out / "features.log", args.threads,
                      "--embedding", "--pooling", "none") as post:
        hidden, labels, splits = features(post, rows)
    logits = frozen_logits(model, hidden)
    report = fit(hidden, labels, splits, logits, args.threads, args.out)
    report.update(model=model.name, examples=len(rows))
    (args.out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
