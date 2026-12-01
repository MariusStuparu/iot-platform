FROM python:3.12-slim
RUN apt-get update && apt-get install -y libdbus-1-3 git && rm -rf /var/lib/apt/lists/*
RUN pip install git+https://github.com/AmpScm/TadoLocal.git

COPY tado-local/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

RUN useradd -u 1000 tado && mkdir -p /data && chown tado:tado /data
USER tado

VOLUME /data
WORKDIR /data

ARG TADO_LOCAL_BRIDGE
ARG TADO_LOCAL_PIN
ENV TADO_LOCAL_BRIDGE=$TADO_LOCAL_BRIDGE
ENV TADO_LOCAL_PIN=$TADO_LOCAL_PIN

EXPOSE 4407

ENTRYPOINT ["/entrypoint.sh"]
