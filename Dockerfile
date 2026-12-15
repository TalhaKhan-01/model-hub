# Model Hub: standard-library Python, no pip packages.
FROM python:3.12.16-slim-bookworm
# iproute2 (ss) names the app behind each proxied call; nothing else is installed.
RUN apt-get update \
 && apt-get install -y --no-install-recommends iproute2 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server.py tour.py configure.py ./
COPY static ./static
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MH_PORT=8765 MH_PROXY_PORT=8766
USER 1000:1000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD ["python3", "-I", "-c", "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ['MH_PORT'], timeout=4)"]
CMD ["python3", "-I", "server.py"]
