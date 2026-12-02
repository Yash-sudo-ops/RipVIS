"""The one place the inpainting pipeline is loaded."""

from pathlib import Path

import torch
from diffusers import AutoPipelineForInpainting
from huggingface_hub import try_to_load_from_cache

from config import Config


POWERPAINT_TASK_TOKENS = ("P_obj", "P_shape", "P_ctxt")


def expand_powerpaint_task_tokens(prompt: str) -> str:
    """Expand PowerPaint's aliases into the ten learned tokenizer embeddings.

    The diffusers checkpoint contains ``P_obj_0`` ... ``P_obj_9`` but a plain
    ``CLIPTokenizer`` does not perform the alias expansion implemented by the
    original PowerPaint wrapper.
    """
    for token in POWERPAINT_TASK_TOKENS:
        expanded = " ".join(f"{token}_{i}" for i in range(10))
        prompt = prompt.replace(token, expanded)
    return prompt


def load_pipeline(cfg: Config, dtype: torch.dtype):
    """Load either PowerPaint/SD1 or SDXL through the same inpainting interface."""
    source = cfg.base_model
    if not Path(source).exists():
        cached_index = try_to_load_from_cache(source, "model_index.json")
        if isinstance(cached_index, str):
            source = str(Path(cached_index).parent)
    return AutoPipelineForInpainting.from_pretrained(
        source, torch_dtype=dtype, variant=cfg.weights_variant or None,
        use_safetensors=True, safety_checker=None, requires_safety_checker=False)
