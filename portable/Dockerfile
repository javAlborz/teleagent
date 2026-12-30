FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18 AS base
COPY --from=trust /ca-certificates.crt /opt/apt-trust.crt
COPY snapshot.sha256 /opt/
RUN rm /etc/apt/sources.list.d/ubuntu.sources \
    && for suite in noble noble-updates noble-security; do \
        echo "deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://snapshot.ubuntu.com/ubuntu/20261217T100000Z/ $suite main universe" >>/etc/apt/sources.list; \
    done \
    && printf 'Acquire::https::CaInfo "/opt/apt-trust.crt";\nAcquire::Retries "4";\nAcquire::By-Hash "no";\n' >/etc/apt/apt.conf.d/99portable \
    && apt-get --error-on=any update \
    && cd /var/lib/apt/lists && sha256sum --check /opt/snapshot.sha256

FROM base AS runtime
RUN DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        login=1:4.13+dfsg1-4ubuntu3.4 passwd=1:4.13+dfsg1-4ubuntu3.4 \
    && test "$(dpkg-query -W -f='${Version}' login)" = '1:4.13+dfsg1-4ubuntu3.4' \
    && test "$(dpkg-query -W -f='${Version}' passwd)" = '1:4.13+dfsg1-4ubuntu3.4' \
    && apt-get check

FROM runtime AS audiosocket
RUN DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gcc libc6-dev uuid-dev
COPY audiosocket/ /src/
RUN bash /src/build.sh

FROM runtime AS pbx
COPY modules.sh pbx/modules.conf /opt/
COPY --from=audiosocket /src/res_audiosocket.so /src/chan_audiosocket.so /opt/audiosocket/
RUN bash /opt/modules.sh \
    && test -f /usr/lib/x86_64-linux-gnu/asterisk/modules/chan_audiosocket.so \
    && rm -rf /var/lib/apt/lists/* /etc/asterisk/* /opt/audiosocket /opt/apt-trust.crt /etc/apt/apt.conf.d/99portable \
    && chmod 755 /etc/asterisk /var/lib/asterisk /var/spool/asterisk
COPY pbx/ /etc/asterisk/
RUN cd /etc/asterisk && touch acl.conf udptl.conf features.conf pjproject.conf ccss.conf \
    && printf '[general]\nenable=no\n' > cdr.conf && cp cdr.conf cel.conf \
    && printf '[general]\ncountry=us\n[us]\ndescription=United States\n' > indications.conf
USER 20101:20101
ENTRYPOINT ["/usr/sbin/asterisk","-f","-g","-C","/etc/asterisk/asterisk.conf"]

FROM runtime AS python
RUN DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3

FROM python AS voice
RUN DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates python3 python3-websockets \
    && rm -rf /var/lib/apt/lists/* /opt/apt-trust.crt /etc/apt/apt.conf.d/99portable
COPY voice.py dialogue.py inventory.py frames.py /opt/
USER 20102:20102
ENTRYPOINT ["python3","-B","/opt/voice.py"]

FROM python AS controller
RUN rm -rf /var/lib/apt/lists/* /opt/apt-trust.crt /etc/apt/apt.conf.d/99portable
COPY controller.py dialogue.py inventory.py frames.py phone.py behavior.py media.py relay.py owner.py /opt/
USER 20103:20103
ENTRYPOINT ["python3","-B","/opt/controller.py"]
