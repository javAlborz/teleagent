FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18 AS pbx
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends asterisk \
    && test -f /usr/lib/x86_64-linux-gnu/asterisk/modules/app_audiosocket.so \
    && rm -rf /var/lib/apt/lists/* /etc/asterisk/* \
    && chmod 755 /etc/asterisk /var/lib/asterisk /var/spool/asterisk
COPY pbx/ /etc/asterisk/
USER 20101:20101
ENTRYPOINT ["/usr/sbin/asterisk","-f","-g","-C","/etc/asterisk/asterisk.conf"]

FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18 AS voice
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates python3 python3-websockets \
    && rm -rf /var/lib/apt/lists/*
COPY voice.py inventory.py /opt/
USER 20102:20102
ENTRYPOINT ["python3","-B","/opt/voice.py"]

FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18 AS controller
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*
COPY controller.py inventory.py /opt/
USER 20103:20103
ENTRYPOINT ["python3","-B","/opt/controller.py"]
