ARG KALIP_INIT_IMAGE=ghcr.io/carlos-sarmiento/kalip-init:latest
FROM ${KALIP_INIT_IMAGE} AS kalip-init

# Floating tag by policy: images pick up upstream patches automatically.
# Never pin a digest here.
FROM python:slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
COPY --from=kalip-init /usr/local/bin/kalip-init /usr/local/bin/kalip-init

# The chmod is the LAST step that writes the app tree and covers what pip
# installed, so any deployer-designated uid:gid can import and run it.
RUN pip install --no-cache-dir . \
    && chmod a+rx /usr/local/bin/docker-entrypoint.sh /usr/local/bin/kalip-init \
    && chmod -R a+rX /app /usr/local/lib/python*/site-packages /usr/local/bin \
    && mkdir -p /run/forgejo-relay \
    && chmod 1777 /run/forgejo-relay

EXPOSE 8080

# A default only; deployers choose the uid:gid. Non-root, non-zero gid.
USER 10001:10001

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["forgejo-relay", "serve"]
