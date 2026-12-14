FROM python:3.12-slim
WORKDIR /app
COPY server.py ./
COPY static ./static
RUN mkdir /data
# Starts as root, gives /data to PUID:PGID, then runs as that user.
# 568 is the "apps" user on TrueNAS SCALE; change PUID/PGID for other systems.
ENV PARKING_DB=/data/parking.db PYTHONUNBUFFERED=1 PUID=568 PGID=568
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/manifest.webmanifest'); sys.exit(0)" || exit 1
CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8080"]
