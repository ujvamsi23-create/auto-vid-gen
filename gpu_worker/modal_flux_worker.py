"""Serverless Modal GPU worker running open-source FLUX.1-schnell for fast 9:16 keyframes.

Deploy once with:
    pip install modal
    modal setup
    modal deploy gpu_worker/modal_flux_worker.py

Then set VISUAL_MODE=remote_gpu and REMOTE_GPU_ENDPOINT_URL=<your modal URL> in .env.
"""

from __future__ import annotations

import base64
import io
import os

import modal


app = modal.App("auto-vid-gen-flux-worker")

flux_image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "torch>=2.5.0",
        "diffusers>=0.32.2",
        "transformers>=4.48.0",
        "accelerate>=1.3.0",
        "sentencepiece>=0.2.0",
        "protobuf>=5.29.0",
        "fastapi[standard]>=0.115.0",
        "Pillow>=11.0.0",
    )
)


@app.cls(
    image=flux_image,
    gpu="L4",
    scaledown_window=120,
    secrets=[],
)
class FluxKeyframeService:
    """Keeps FLUX.1-schnell warm briefly across scene batches for <3s per keyframe."""

    @modal.enter()
    def load_model(self) -> None:
        import torch
        from diffusers import FluxPipeline

        self.pipe = FluxPipeline.from_pretrained(
            os.getenv("IMAGE_MODEL_ID", "black-forest-labs/FLUX.1-schnell"),
            torch_dtype=torch.bfloat16,
            token=os.getenv("HF_TOKEN") or None,
        ).to("cuda")

    @modal.fastapi_endpoint(method="POST")
    def generate(self, payload: dict) -> dict:
        import torch

        prompt = str(payload["prompt"])
        width = int(payload.get("width", 576))
        height = int(payload.get("height", 1024))
        steps = int(payload.get("steps", 4))
        seed = int(payload.get("seed", 1000))

        expected_token = os.getenv("REMOTE_GPU_AUTH_TOKEN", "")
        if expected_token and payload.get("auth_token") != expected_token:
            return {"error": "Unauthorized"}

        generator = torch.Generator(device="cuda").manual_seed(seed)
        image = self.pipe(
            prompt=prompt,
            width=width,
            height=height,
            num_inference_steps=steps,
            guidance_scale=0.0,
            generator=generator,
        ).images[0]

        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return {
            "image_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "width": width,
            "height": height,
        }
