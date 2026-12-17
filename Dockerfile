FROM python:3.12-slim
LABEL com.moyo.nas-iptv.project="nas-iptv" com.moyo.nas-iptv.component="web-worker"
ARG APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
    && apt-get update && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg tzdata tesseract-ocr tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY iptv iptv
COPY tools tools
COPY seed seed
COPY entrypoint.sh entrypoint.sh
ENV IPTV_DATA=/data PYTHONUNBUFFERED=1
ENTRYPOINT ["/app/entrypoint.sh"]
