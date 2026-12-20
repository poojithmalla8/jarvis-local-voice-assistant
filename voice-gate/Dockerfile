# Local voice gate: speaker check + Speech-to-Phrase first, faster-whisper fallback.
# CPU-only torch. The ECAPA model is downloaded once into /data/models.
FROM python:3.12-slim
ENV PIP_NO_CACHE_DIR=1 PYTHONUNBUFFERED=1 HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HUB_DISABLE_IMPLICIT_TOKEN=1 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
RUN pip install torch==2.5.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cpu \
 && pip install speechbrain==1.0.3 "huggingface_hub==0.25.2" wyoming==1.5.4 aiohttp==3.10.11 "numpy<2.2"
WORKDIR /app
COPY app.py /app/app.py
EXPOSE 10310 10311 10312
CMD ["python3", "/app/app.py"]
