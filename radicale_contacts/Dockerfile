ARG BUILD_FROM=ghcr.io/home-assistant/base:latest
FROM ${BUILD_FROM}

RUN apk add --no-cache nginx python3 py3-pip \
 && python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir "radicale==3.*" "fritzconnection==1.*"

ENV PATH="/opt/venv/bin:${PATH}"
COPY rootfs/ /
RUN chmod +x /run.sh

CMD ["/run.sh"]
