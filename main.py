import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    # Resolve the script directory
    script_path = Path(__file__).resolve()
    script_dir = script_path.parent
    
    # Find PREDICTED.json beside the script or in /bot/
    predicted_path = script_dir / "PREDICTED.json"
    if not predicted_path.exists():
        predicted_path = Path("/bot/PREDICTED.json")
    
    if not predicted_path.exists():
        print(f"ERROR: PREDICTED.json not found at {script_dir}/PREDICTED.json or /bot/PREDICTED.json", file=sys.stderr)
        return 1
    
    # Get output directory from environment
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")).resolve()
    
    # Create output directory
    output_dir.mkdir(parents=True, exist_ok=True)
    
    # Destination path
    dest_path = output_dir / "PREDICTED.json"
    
    # Copy byte-identical
    shutil.copy2(predicted_path, dest_path)
    
    # Verify copy
    src_size = predicted_path.stat().st_size
    dst_size = dest_path.stat().st_size
    
    if src_size != dst_size:
        print(f"ERROR: Size mismatch after copy: {src_size} != {dst_size}", file=sys.stderr)
        return 1
    
    print(f"Copied PREDICTED.json ({src_size} bytes) to {dest_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
