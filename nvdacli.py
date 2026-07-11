"""Repository entry point for the NVDACli client."""

import runpy
from pathlib import Path


if __name__ == "__main__":
	runpy.run_path(
		str(Path(__file__).parent / "plugins" / "nvda-cli" / "scripts" / "nvdacli.py"),
		run_name="__main__",
	)
