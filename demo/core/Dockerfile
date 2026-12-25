# The demo core: the pinned release image of Kütüphane, with the seed script and the sample books.
# Build context: the demo folder (compose.yml: build.context ".", dockerfile core/Dockerfile).
FROM ghcr.io/ekaynac/kutuphane:v1.1.1

USER root
RUN mkdir -p /veri /demo
COPY --chown=10001:10001 veri /veri
COPY --chown=10001:10001 core/baslat.py core/db-roles.sql core/vitrin-okur.sql /demo/
USER kutuphane

ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python", "-u", "/demo/baslat.py"]
