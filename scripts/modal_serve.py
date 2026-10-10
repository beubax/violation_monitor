"""Authenticated serving declaration. Import is local; Task7 owns deployment."""
import json
from pathlib import Path
import sys

import modal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from policy_trace_monitor.serving import runtime_release, server_args

CONFIG = json.loads((ROOT / "configs/serve.json").read_text())
SOURCE_FILES = (
    "scripts/modal_serve.py", "configs/serve.json", "serving/requirements.lock",
    "src/policy_trace_monitor/__init__.py", "src/policy_trace_monitor/serving.py",
    "src/policy_trace_monitor/data.py", "src/policy_trace_monitor/prompts.py",
    "src/policy_trace_monitor/train.py", "src/policy_trace_monitor/splits.py",
    "src/policy_trace_monitor/tracking.py", "src/policy_trace_monitor/readiness.py",
)
RUNTIME_ENV = {
    "HF_HOME": "/model-cache", "VLLM_CACHE_ROOT": "/compile-cache/vllm",
    "TORCHINDUCTOR_CACHE_DIR": "/compile-cache/torchinductor",
    "TVM_FFI_CACHE_DIR": f"/compile-cache/tvm-ffi/{CONFIG['serving_image'].split('@sha256:')[1]}",
    "VLLM_ALLOW_RUNTIME_LORA_UPDATING": "0", "VLLM_PLUGINS": "",
    "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1",
    "PYTHONPATH": "/opt/trace-examiner/src:/opt/trace-examiner/scripts",
    "VLLM_LOGGING_LEVEL": "CRITICAL",
}
image = modal.Image.from_registry(CONFIG["serving_image"]).run_commands(
    "ln -s /usr/bin/python3.12 /usr/local/bin/python",
).pip_install_from_requirements(
    ROOT / "serving/requirements.lock",
    extra_index_url="https://download.pytorch.org/whl/cu129",
).entrypoint([]).env(RUNTIME_ENV)
for source in SOURCE_FILES:
    image = image.add_local_file(ROOT / source, f"/opt/trace-examiner/{source}")

app = modal.App("trace-examiner-serve")


@app.function(image=image, gpu="L4", cpu=2, memory=16384, min_containers=0,
              max_containers=1, scaledown_window=60, timeout=1800, include_source=False, serialized=True,
              volumes={
                  "/model-cache": modal.Volume.from_name("trace-examiner-serving-model-cache", create_if_missing=False),
                  "/compile-cache": modal.Volume.from_name("trace-examiner-serving-compile-cache", create_if_missing=False),
                  "/releases": modal.Volume.from_name("trace-examiner-serving-releases", create_if_missing=False)
                      .with_mount_options(read_only=True),
              })
@modal.web_server(8000, requires_proxy_auth=True, startup_timeout=900)
def serve():
    import os
    import subprocess

    # Override inherited dynamic-update/content-logging controls at startup too.
    os.environ.update(RUNTIME_ENV)
    release = runtime_release(CONFIG, Path("/releases"))
    subprocess.Popen([sys.executable, "-m", "vllm.entrypoints.openai.api_server",
                      "--host", "0.0.0.0", "--port", "8000", *server_args(CONFIG, release)],
                     env=os.environ.copy(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
