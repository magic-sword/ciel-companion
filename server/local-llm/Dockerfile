# ローカル LLM（llama.cpp の llama-server）と、GPU・CPU の形を切り替える係（supervisor.py）。docs/operations/shared-llm-api-ja.md。
# llama.cpp は b12977（2026-12-04）のイメージに固める（Qwen3.5・Qwen4 に対応。試験用APIで両方を測った版）
FROM ghcr.io/ggml-org/llama.cpp@sha256:e401af28fa80f68225d6190cec7e7d4c2743bb14cbfa0ec201a36abf12a4a620
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-venv \
 && python3 -m venv /opt/vision-venv \
 && /opt/vision-venv/bin/pip install --no-cache-dir Pillow==13.0.0 \
 && rm -rf /var/lib/apt/lists/*
COPY supervisor.py gateway.py /opt/local-llm/
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s CMD python3 -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('LOCAL_LLM_PORT','8094')+'/health',timeout=3)"
ENTRYPOINT ["/opt/vision-venv/bin/python", "/opt/local-llm/supervisor.py"]
