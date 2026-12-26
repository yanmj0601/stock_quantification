ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}

WORKDIR /app

# 先复制源码和 README，再由 setuptools 安装当前项目。
COPY pyproject.toml README.md ./
COPY src ./src
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir --index-url "$PIP_INDEX_URL" .

EXPOSE 8000
CMD ["evoquant", "--host", "0.0.0.0", "--port", "8000"]
