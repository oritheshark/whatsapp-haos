ARG BUILD_FROM
FROM ${BUILD_FROM}
# jq reads the Home Assistant options file
RUN apt-get update \
 && apt-get install -y --no-install-recommends jq \
 && rm -rf /var/lib/apt/lists/*
COPY run.sh /run-ha.sh
RUN chmod +x /run-ha.sh
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/run-ha.sh"]
