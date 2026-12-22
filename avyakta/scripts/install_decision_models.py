"""Download the optional, public decision-model checkpoints used by Avyakta's isolated sidecar.

Run this with the Python from ~/.zillers-models-venv after installing thx02[local], laya and
huggingface_hub. The THX-02 checkpoint is about 9.6 GB; both repositories are public and do
not require a Hugging Face token.
"""
from __future__ import annotations

import os
from pathlib import Path

from huggingface_hub import snapshot_download


ROOT = Path(os.path.expanduser(os.environ.get("ZILLERS_MODELS_DIR") or "~/zillers-models"))
CHECKPOINTS = (
    ("HAL-X-AI/THX-02", ROOT / "thx02"),
    ("convaiinnovations/laya-typed-decisions", ROOT / "laya"),
)


def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    for repo, destination in CHECKPOINTS:
        print(f"Downloading {repo} into {destination}", flush=True)
        snapshot_download(repo_id=repo, local_dir=str(destination))
        if not any(destination.rglob("*.safetensors")):
            raise RuntimeError(f"No safetensors checkpoint found for {repo}")
        print(f"Verified checkpoint files for {repo}", flush=True)


if __name__ == "__main__":
    main()
