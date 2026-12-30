# The books app on its own server. Build from the repository root: see deploy/README.md.
# Pin CLOUDFLARED to a release tag once the server works.
ARG CLOUDFLARED=latest
FROM cloudflare/cloudflared:${CLOUDFLARED} AS tunnel

FROM python:3.12-slim
COPY --from=tunnel /usr/local/bin/cloudflared /usr/local/bin/cloudflared
RUN useradd --system --home-dir /data books
WORKDIR /app
COPY deploy/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY books books
COPY deploy/books deploy/start.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/books /usr/local/bin/start.sh
ENV BOOKS_DB=/data/books.db BOOKS_SECURE_COOKIE=1 PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1
CMD ["start.sh"]
