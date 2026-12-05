ARG PYTHON_VERSION=3.11
FROM python:${PYTHON_VERSION}-slim AS build

WORKDIR /app

# 被控端镜像：用于 Linux 上跑 headless 采集 / 集成测试。
# 真实桌面捕获依赖 Windows GDI，正式部署走 Windows EXE。
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV STXDESK_HOST=0.0.0.0 \
    STXDESK_PORT=8443

EXPOSE 8443
CMD ["python", "app.py"]
