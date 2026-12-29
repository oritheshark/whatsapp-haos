# Base image is set here: Home Assistant no longer reads build.yaml.
# python:3.13-alpine3.23 is multi-arch (amd64 and aarch64).
FROM python:3.15-alpine3.23
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt
COPY gateway.py .
CMD ["python", "-u", "/app/gateway.py"]
