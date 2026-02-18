FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

CMD ["python", "dns_block_scheduler.py", "--config", "/etc/dns-block-scheduler/config.yaml", "--policy", "/etc/dns-block-scheduler/policy.yaml"]
