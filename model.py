"""Local MLX inference. No remote generation and no model download by default."""
import os
from pathlib import Path

MODEL = "Qwen/Qwen2.5-Coder-1.5B-Instruct"
REVISION = "2e1fd397ee46e1388853d2af2c993145b0f1098a"


class LocalModel:
    def __init__(self):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        from huggingface_hub import snapshot_download
        from mlx_lm import load

        location = snapshot_download(MODEL, revision=REVISION, local_files_only=True)
        if not (Path(location) / "model.safetensors").exists():
            raise FileNotFoundError("Missing model weights. See README.md for the download command.")
        self.model, self.tokenizer = load(location)

    def __call__(self, prompt):
        from mlx_lm import stream_generate
        from mlx_lm.sample_utils import make_sampler

        tokens = self.tokenizer.apply_chat_template(
            [{"role": "user", "content": prompt}], tokenize=True,
            add_generation_prompt=True, return_dict=False,
        )
        result = []
        for part in stream_generate(
            self.model, self.tokenizer, prompt=tokens, sampler=make_sampler(temp=0), max_tokens=24
        ):
            result.append(part.text)
        return "".join(result).strip(), part.prompt_tokens, part.generation_tokens
