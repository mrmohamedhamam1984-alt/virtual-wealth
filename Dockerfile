# Virtual Wealth — production image (Python standard library only, no pip deps)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VW_HOST=0.0.0.0 \
    VW_PORT=8765 \
    VW_DATA_DIR=/data \
    VW_SECURE_COOKIES=1 \
    VW_OPEN_BROWSER=0

WORKDIR /app
COPY virtualnet/ ./virtualnet/
COPY web/ ./web/
COPY run.py ./

# SQLite database + card pepper key live on the mounted Fly volume.
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8765
CMD ["python", "run.py"]
