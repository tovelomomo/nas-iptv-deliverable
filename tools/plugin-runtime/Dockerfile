FROM python:3.12-slim
LABEL com.moyo.nas-iptv.project="nas-iptv" com.moyo.nas-iptv.component="plugins"
ARG APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
    && apt-get update && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg nodejs \
    && rm -rf /var/lib/apt/lists/*
COPY tools/plugin-runtime/requirements.txt /tmp/plugin-requirements.txt
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple --retries 2 --timeout 30 -r /tmp/plugin-requirements.txt
