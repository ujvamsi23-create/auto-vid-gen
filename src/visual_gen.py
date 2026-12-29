"""Local open-source visual generation using Hugging Face diffusers with VRAM management."""

from __future__ import annotations

import gc
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import torch

from src.config import Settings


@dataclass
class SceneAsset:
    """Generated visual asset for one storyboard scene."""

    scene_number: int
    asset_type: str  # "image" or "video"
    path: Path
    duration_seconds: float
    motion_hint: str


def _clear_vram() -> None:
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.ipc_collect()


class VisualGenerator:
    """Generates 9:16 keyframes (FLUX.1-schnell) or native video clips (CogVideoX-2B) sequentially."""

    def __init__(self, settings: Settings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger

    def _effective_mode(self) -> str:
        mode = self.settings.visual_mode
        if mode == "video":
            if not torch.cuda.is_available():
                self.logger.warning("CUDA unavailable; falling back from video mode to keyframe mode.")
                return "keyframe"
            vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
            if vram_gb < 12.0:
                self.logger.warning("Detected %.1f GB VRAM (<12 GB); falling back to keyframe mode.", vram_gb)
                return "keyframe"
            return "video"
        return "keyframe"

    def _generate_keyframes(self, scenes: list[dict[str, Any]], work_dir: Path) -> list[SceneAsset]:
        from diffusers import FluxPipeline

        has_cuda = torch.cuda.is_available()
        dtype = torch.bfloat16 if (has_cuda and torch.cuda.is_bf16_supported()) else (torch.float16 if has_cuda else torch.float32)

        pipe = None
        assets: list[SceneAsset] = []
        try:
            load_kwargs: dict[str, Any] = {
                "torch_dtype": dtype,
                "token": self.settings.hf_token,
            }

            if has_cuda and self.settings.enable_4bit_quant:
                try:
                    from diffusers import PipelineQuantizationConfig

                    load_kwargs["quantization_config"] = PipelineQuantizationConfig(
                        quant_backend="bitsandbytes_4bit",
                        quant_kwargs={
                            "load_in_4bit": True,
                            "bnb_4bit_quant_type": "nf4",
                            "bnb_4bit_compute_dtype": dtype,
                        },
                    )
                    self.logger.info("Using 4-bit NF4 quantization for %s", self.settings.image_model_id)
                except Exception as quant_exc:
                    self.logger.warning("4-bit quantization unavailable (%s); loading standard dtype.", quant_exc)

            self.logger.info("Loading FluxPipeline (%s, dtype=%s)", self.settings.image_model_id, dtype)
            pipe = FluxPipeline.from_pretrained(self.settings.image_model_id, **load_kwargs)

            if has_cuda and self.settings.enable_cpu_offload:
                pipe.enable_model_cpu_offload()
            elif has_cuda:
                pipe = pipe.to("cuda")

            if hasattr(pipe, "vae") and hasattr(pipe.vae, "enable_tiling"):
                pipe.vae.enable_tiling()

            for idx, scene in enumerate(scenes):
                scene_num = int(scene["scene_number"])
                prompt = f"{scene['visual_prompt']}, vertical 9:16 aspect ratio, ultra detailed, cinematic lighting"
                out_path = work_dir / f"scene_{scene_num:02d}.png"
                generator = torch.Generator(device="cpu").manual_seed(1000 + idx)

                self.logger.info("Rendering keyframe %d/%d -> %s", idx + 1, len(scenes), out_path.name)
                result = pipe(
                    prompt=prompt,
                    # Round up to model block boundaries so 1080 never becomes 1072.
                    width=(self.settings.image_width + 15) // 16 * 16,
                    height=(self.settings.image_height + 15) // 16 * 16,
                    num_inference_steps=self.settings.image_steps,
                    guidance_scale=0.0,
                    generator=generator,
                )
                result.images[0].save(out_path)
                assets.append(
                    SceneAsset(
                        scene_number=scene_num,
                        asset_type="image",
                        path=out_path,
                        duration_seconds=float(scene["duration_seconds"]),
                        motion_hint=str(scene.get("motion_hint", "slow push-in")),
                    )
                )
                _clear_vram()
        finally:
            del pipe
            _clear_vram()
            self.logger.info("Unloaded keyframe pipeline and cleared CUDA cache.")

        return assets

    def _generate_native_videos(self, scenes: list[dict[str, Any]], work_dir: Path) -> list[SceneAsset]:
        from diffusers import CogVideoXPipeline
        from diffusers.utils import export_to_video

        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        pipe = None
        assets: list[SceneAsset] = []
        try:
            self.logger.info("Loading CogVideoXPipeline (%s, dtype=%s)", self.settings.video_model_id, dtype)
            pipe = CogVideoXPipeline.from_pretrained(
                self.settings.video_model_id,
                torch_dtype=dtype,
                token=self.settings.hf_token,
            )
            if self.settings.enable_cpu_offload:
                pipe.enable_model_cpu_offload()
            else:
                pipe = pipe.to("cuda")
            if hasattr(pipe, "vae"):
                pipe.vae.enable_slicing()
                pipe.vae.enable_tiling()

            for idx, scene in enumerate(scenes):
                scene_num = int(scene["scene_number"])
                prompt = f"{scene['visual_prompt']}. Motion: {scene['motion_hint']}. Vertical 9:16 framing."
                out_path = work_dir / f"scene_{scene_num:02d}.mp4"
                generator = torch.Generator(device="cpu").manual_seed(2000 + idx)

                self.logger.info("Generating video clip %d/%d -> %s", idx + 1, len(scenes), out_path.name)
                frames = pipe(
                    prompt=prompt,
                    width=(self.settings.image_width + 15) // 16 * 16,
                    height=(self.settings.image_height + 15) // 16 * 16,
                    num_videos_per_prompt=1,
                    num_inference_steps=25,
                    num_frames=49,
                    guidance_scale=6.0,
                    generator=generator,
                ).frames[0]
                export_to_video(frames, str(out_path), fps=8)
                assets.append(
                    SceneAsset(
                        scene_number=scene_num,
                        asset_type="video",
                        path=out_path,
                        duration_seconds=float(scene["duration_seconds"]),
                        motion_hint=str(scene.get("motion_hint", "native")),
                    )
                )
                _clear_vram()
        finally:
            del pipe
            _clear_vram()
            self.logger.info("Unloaded native video pipeline and cleared CUDA cache.")

        return assets

    def generate_scenes(self, scenes: list[dict[str, Any]], work_dir: Path) -> list[SceneAsset]:
        """Dispatch to keyframe or native video mode based on config and VRAM."""
        work_dir.mkdir(parents=True, exist_ok=True)
        mode = self._effective_mode()
        self.logger.info("Starting visual generation in '%s' mode for %d scenes.", mode, len(scenes))
        if mode == "video":
            return self._generate_native_videos(scenes, work_dir)
        return self._generate_keyframes(scenes, work_dir)
