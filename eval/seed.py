"""Put 20 demo documents into the inbox. `make seed`

The running worker picks them up from there. Without a running worker they wait in the
inbox folder until it starts.
"""

import shutil
import tempfile
from pathlib import Path

from core.config import get_settings
from eval.generate_synthetic import generate

DEMO_SEED = 2026


def main() -> None:
    inbox = get_settings().inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        # 19 documents and one duplicate. One of them has totals that do not add up.
        docs = generate(19, Path(folder), DEMO_SEED, special=1)
        for doc in docs:
            shutil.copy(Path(folder) / doc.file, inbox / doc.file)
    print(f"Copied {len(docs)} demo documents to {inbox}. The worker processes them from there.")


if __name__ == "__main__":
    main()
