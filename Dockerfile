FROM docker:29-cli
RUN apk add --no-cache python3 py3-yaml openssl
COPY server.py pin.py index.html catalog.json font.woff2 THIRD_PARTY.md LICENSE /app/
COPY icons /app/icons
COPY licences /app/licences
ARG VERSION=
ENV APP_VERSION=$VERSION
EXPOSE 8102
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s CMD wget -qO- http://127.0.0.1:8102/health 2>/dev/null || wget --no-check-certificate -qO- https://127.0.0.1:8102/health
ENTRYPOINT []
CMD ["python3", "-u", "/app/server.py"]
